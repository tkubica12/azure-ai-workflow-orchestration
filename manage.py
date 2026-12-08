"""Operator CLI. Hosted sessions use expiring Entra delegation, never public secrets."""

import argparse
import json
import os
import secrets
import subprocess
import time
import uuid
from pathlib import Path
from urllib.request import Request, urlopen

from azure.containerapps.sandbox import SandboxState
from demo import (RESOURCE_GROUP, SUBSCRIPTION, REGION, SCENARIOS, credential,
                  sandbox_group)

LOCAL = Path(".local")
SESSION = LOCAL / "session.json"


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
        request = Request(os.environ["AUTOMATION_TRIGGER_URL"],
                          data=json.dumps(data).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=300) as response:
            print(response.read().decode())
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
    for name in ("provision", "start", "stop"):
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
