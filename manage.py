"""Operator CLI. Hosted sessions use expiring Entra delegation, never public secrets."""

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from azure.containerapps.sandbox import SandboxState
from demo import (RESOURCE_GROUP, SUBSCRIPTION, REGION, SCENARIOS, credential,
                  sandbox_group)

LOCAL = Path(".local")
SESSION = LOCAL / "session.json"
AUTOMATION = f"https://auto.{REGION}.logic.azure.com/automationProjects/rescue-learning/applications/rescue-app"
AUTOMATION_VERSION = "2026-04-01-preview"


def load():
    return json.loads(SESSION.read_text())


def call(operation, data):
    session = load()
    request = Request(session["url"] + "/tools/" + operation,
                      data=json.dumps(data).encode(), method="POST",
                      headers={"Content-Type": "application/json",
                               "Authorization": "Bearer " + session["key"]})
    with urlopen(request, timeout=300) as response:
        return json.load(response)


def box():
    return sandbox_group().get_sandbox_client(load()["sandbox_id"])


def automation_request(path, method="GET", body=None):
    token = credential().get_token("api://de712aed-bfe7-4949-9833-aacfebd5fd5b/.default").token
    separator = "&" if "?" in path else "?"
    request = Request(f"{AUTOMATION}/{path}{separator}api-version={AUTOMATION_VERSION}",
                      data=json.dumps(body).encode() if body is not None else None,
                      method=method, headers={"Authorization": "Bearer " + token,
                                              "Content-Type": "application/json",
                                              **({"If-Match": "*"} if method == "PUT" else {})})
    try:
        with urlopen(request, timeout=300) as response:
            data = response.read()
            return json.loads(data) if data else None
    except HTTPError as error:
        LOCAL.mkdir(exist_ok=True)
        destination = LOCAL / "automation-error.json"
        destination.write_bytes(error.read())
        raise RuntimeError(f"Automation {method} {path}: HTTP {error.code}; details in {destination}") from error


def deploy_automation():
    session = load()
    with urlopen(session["url"] + "/health", timeout=10):
        pass
    workflow = json.loads(Path("automation.workflow.json").read_text())
    parameters = {"toolsUrl": {"type": "String", "value": session["url"]},
                  "demoKey": {"type": "String", "value": session["key"]}}
    automation_request("vfs/order-rescue/workflow-draft.json", "PUT", workflow)
    automation_request("vfs/parameters-draft.json", "PUT", parameters)
    files = {"order-rescue/workflow.json": workflow, "parameters.json": parameters}
    try:
        automation_request("deployWorkflowArtifacts", "POST", {"files": files})
    except RuntimeError as error:
        if not isinstance(error.__cause__, HTTPError) or error.__cause__.code != 502:
            raise
        actual = automation_request("workflows/order-rescue?$expand=parameters.json")["properties"]["files"]
        expected = {"workflow.json": workflow, "parameters.json": parameters}
        if any(actual.get(name) != content for name, content in expected.items()):
            raise
        print("Automation returned HTTP 502; exact deployed artifacts confirmed by read-back. Validating runtime.",
              file=sys.stderr)
    automation_request("workflows/order-rescue/validate", "POST",
                       {"properties": {"definition": workflow["definition"], "kind": workflow["kind"]}})
    published = automation_request("workflows/order-rescue")
    if published["properties"]["files"]["workflow.json"] != workflow:
        raise RuntimeError("Published Automation definition does not match the source.")
    callback = automation_request("workflows/order-rescue/triggers/Order_rescue_requested/listCallbackUrl",
                                  "POST", {})
    (LOCAL / "automation-trigger.txt").write_text(callback["value"])
    print(json.dumps({"workflow": "order-rescue", "health": published["properties"]["health"],
                      "trigger": "saved privately in .local/automation-trigger.txt"}))


def start():
    LOCAL.mkdir(exist_ok=True)
    if SESSION.exists():
        previous = box()
        existing = previous.get()
        if existing.state == SandboxState.RUNNING:
            raise RuntimeError("Demo is already running. Stop it before starting a new session.")
        previous.delete()
    group = sandbox_group()
    host = group.begin_create_sandbox(
        disk="python-3.13", auto_suspend_seconds=1800,
        labels={"purpose": "rescue-host"},
    ).result()
    key = secrets.token_urlsafe(32)
    # Persist recovery information before any subsequent network operation.
    SESSION.write_text(json.dumps({"sandbox_id": host.sandbox_id, "key": key, "url": ""}, indent=2))
    try:
        token_data = {}
        for audience in ("https://durabletask.io", "https://dynamicsessions.io",
                         "https://cognitiveservices.azure.com"):
            token = credential().get_token(audience + "/.default")
            token_data[audience] = {"token": token.token, "expires_on": token.expires_on}
        host.write_file("/app/tokens.json", json.dumps(token_data), mode="0600")
        for name in ("demo.py", "server.py", "dts.py", "requirements.txt"):
            host.write_file("/app/" + name, Path(name).read_bytes())
        host.write_file("/app/session.env",
                        f"export SESSION_TOKENS=/app/tokens.json\nexport DEMO_KEY={key}\n",
                        mode="0600")
        install = host.exec(
            "cd /app && python3 -m pip install --index-url "
            "https://packagefeedproxy.microsoft.io/pypi/simple/ -q -r requirements.txt")
        if install.exit_code:
            raise RuntimeError(install.stderr)
        launch = host.exec(
            "cd /app; . ./session.env; "
            "nohup python3 server.py >server.log 2>&1 & echo $! >server.pid; "
            "nohup python3 dts.py >worker.log 2>&1 & echo $! >worker.pid")
        if launch.exit_code:
            raise RuntimeError(launch.stderr)
        port = host.add_port(8080, anonymous=True)
        session = {"sandbox_id": host.sandbox_id, "key": key, "url": port.url,
                   "started_at": time.time(), "session_limit_seconds": 1500}
        SESSION.write_text(json.dumps(session, indent=2))
        for _ in range(20):
            try:
                with urlopen(port.url + "/health", timeout=10) as response:
                    health = json.load(response)
                break
            except OSError:
                time.sleep(2)
        else:
            raise RuntimeError("Hosted API did not become healthy")
        print(json.dumps({"sandbox_id": host.sandbox_id, "url": port.url, "health": health,
                          "limit": "25 minutes; stop explicitly afterwards"}, indent=2))
    except Exception:
        host.stop()
        raise


def stop():
    host = box()
    host.stop()
    print(json.dumps({"sandbox_id": host.sandbox_id, "state": str(host.get().state)}))


def run(scenario, engine):
    run_id = engine + "-" + scenario + "-" + uuid.uuid4().hex[:8]
    data = {"run": run_id, "engine": engine, "scenario": scenario}
    if engine == "dts":
        from dts import client
        client().schedule_new_orchestration("rescue", input=data, instance_id=run_id)
    else:
        trigger = os.environ.get("AUTOMATION_TRIGGER_URL") or (LOCAL / "automation-trigger.txt").read_text().strip()
        request = Request(trigger,
                          data=json.dumps(data).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=300)
        except HTTPError as error:
            response = error
        with response:
            provider_run = response.headers.get("x-ms-workflow-run-id")
            if not provider_run:
                raise RuntimeError(f"Automation returned HTTP {response.status} without a run ID. Inspect the portal; do not retry.")
            session = load()
            session.setdefault("automation_runs", {})[run_id] = provider_run
            SESSION.write_text(json.dumps(session, indent=2))
            print("Automation workflow run:", provider_run)
            if response.status >= 400:
                raise RuntimeError(f"Automation trigger returned HTTP {response.status} for {run_id}; inspect run {provider_run}.")
    print(run_id)


def approve_run(run, approved):
    state = call("status", {"run": run})
    proposal = json.loads(state["run"]["proposal"])
    answer = {"hash": proposal["hash"], "approved": approved}
    result = call("approve", {"run": run, **answer})
    if state["run"]["engine"] == "dts":
        from dts import client
        client().raise_orchestration_event(run, "approval", data=answer)
    print(json.dumps(result, indent=2))


def capture(run):
    result = call("status", {"run": run})
    if result["run"]["engine"] == "dts":
        from dts import client
        state = client().get_orchestration_state(run)
        result["dts"] = {"instance_id": run, "status": state.runtime_status.name,
                         "output": state.serialized_output,
                         "custom_status": state.serialized_custom_status}
        result["history"] = [{"type": type(event).__name__, **event.to_dict()}
                             for event in client().get_orchestration_history(run)]
    else:
        provider_run = load()["automation_runs"][run]
        state = automation_request(f"workflows/order-rescue/runs/{provider_run}?$expand=properties/actions,workflow/properties")
        properties = state["properties"]
        result["automation"] = {"run_id": provider_run, "status": properties["status"],
                                 "start_time": properties.get("startTime"), "end_time": properties.get("endTime"),
                                 "actions": {name: {key: value for key, value in action.items()
                                                    if key in ("status", "code", "startTime", "endTime", "error")}
                                             for name, action in properties.get("actions", {}).items()}}
    destination = Path("evidence") / (run + ".json")
    destination.parent.mkdir(exist_ok=True)
    destination.write_text(json.dumps(result, indent=2, default=str) + "\n")
    print(destination)


def worker(action):
    host = box()
    if action == "crash":
        result = host.exec("cd /app && pid=$(cat worker.pid) && kill -9 $pid && sleep 1 && "
                           "if kill -0 $pid 2>/dev/null; then echo 'Worker still exists' >&2; exit 1; fi")
    else:
        result = host.exec("cd /app; . ./session.env; "
                           "nohup python3 dts.py >>worker.log 2>&1 & echo $! >worker.pid")
    if result.exit_code:
        raise RuntimeError(result.stderr)
    print(action)


def provision():
    subprocess.run(["az", "group", "create", "-n", RESOURCE_GROUP, "-l", REGION,
                    "--subscription", SUBSCRIPTION, "-o", "none"], check=True)
    subprocess.run(["az", "deployment", "group", "create", "-g", RESOURCE_GROUP,
                    "--subscription", SUBSCRIPTION, "--template-file", "infra.bicep",
                    "--name", "rescue-demo", "-o", "none"], check=True)
    print("Assign the scoped data roles listed in README.md, then enable and upload the static website.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("provision", "start", "stop", "deploy-automation"):
        commands.add_parser(name)
    p = commands.add_parser("run")
    p.add_argument("scenario", choices=SCENARIOS)
    p.add_argument("--engine", choices=("dts", "automation"), default="dts")
    p = commands.add_parser("approve")
    p.add_argument("run")
    p.add_argument("--reject", action="store_true")
    for name in ("status", "capture"):
        commands.add_parser(name).add_argument("run")
    commands.add_parser("worker").add_argument("action", choices=("crash", "restart"))
    args = parser.parse_args()
    if args.command == "provision":
        provision()
    elif args.command == "deploy-automation":
        deploy_automation()
    elif args.command == "start":
        start()
    elif args.command == "stop":
        stop()
    elif args.command == "run":
        run(args.scenario, args.engine)
    elif args.command == "approve":
        approve_run(args.run, not args.reject)
    elif args.command == "status":
        print(json.dumps(call("status", {"run": args.run}), indent=2))
    elif args.command == "capture":
        capture(args.run)
    elif args.command == "worker":
        worker(args.action)
