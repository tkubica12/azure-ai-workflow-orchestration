"""Shared activities, not a shared orchestrator. All business data is fictional."""

import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from azure.core.credentials import AccessToken
from azure.identity import AzureCliCredential
from azure.containerapps.sandbox import SandboxGroupClient, EgressPolicy, endpoint_for_region
from openai import OpenAI

SUBSCRIPTION = "673af34d-6b28-41dc-bc7b-f507418045e6"
RESOURCE_GROUP = "rg-workflow-rescue-demo"
REGION = "swedencentral"
SCHEDULER = "https://rescue-nvxesfbe-geg6bndm.swedencentral.durabletask.io"
MODEL = "foundry-showcase-guardrail"
MODEL_URL = "https://tomaskubica-foundry-resource.openai.azure.com/openai/v1/"
REQUEST = "Rescue 200 M8 steel bolts by 2026-12-11. Original cost USD 2000. Allow at most 8% extra, otherwise ask a human."
SCENARIOS = ("happy", "retry", "approval", "stale")


class DemoError(Exception):
    pass


class TransientSupplierError(DemoError):
    pass


class SessionCredential:
    """Optional expiring operator delegation for a short hosted demonstration."""

    def get_token(self, *scopes, **_kwargs):
        tokens = json.loads(Path(os.environ["SESSION_TOKENS"]).read_text())
        scope = scopes[0].removesuffix("/.default").rstrip("/")
        token = tokens[scope]
        if token["expires_on"] <= time.time() + 30:
            raise DemoError("Operator token expired. Stop and start a new demo session.")
        return AccessToken(token["token"], token["expires_on"])


def credential():
    if "SESSION_TOKENS" in os.environ:
        return SessionCredential()
    return AzureCliCredential(subscription=SUBSCRIPTION)


def sandbox_group():
    return SandboxGroupClient(
        endpoint_for_region(REGION), credential(),
        subscription_id=SUBSCRIPTION, resource_group=RESOURCE_GROUP, sandbox_group="rescue",
    )


@contextmanager
def connect():
    path = Path(os.environ.get("DEMO_DB", ".local/demo.sqlite"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, engine TEXT NOT NULL, scenario TEXT NOT NULL,
            created REAL NOT NULL, proposal TEXT, approval TEXT);
        CREATE TABLE IF NOT EXISTS attempts (
            run TEXT, supplier TEXT, count INTEGER, PRIMARY KEY(run,supplier));
        CREATE TABLE IF NOT EXISTS reservations (
            operation TEXT PRIMARY KEY, run TEXT NOT NULL UNIQUE,
            proposal TEXT NOT NULL, result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS trace (
            run TEXT, at REAL, step TEXT, detail TEXT);
    """)
    try:
        with db:
            yield db
    finally:
        db.close()


def record(run, step, detail):
    with connect() as db:
        db.execute("INSERT INTO trace VALUES (?,?,?,?)", (run, time.time(), step, json.dumps(detail)))
    return detail


def run_info(run):
    with connect() as db:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
    if row is None:
        raise DemoError("Unknown run")
    return dict(row)


def begin(data):
    run, engine, scenario = data["run"], data["engine"], data["scenario"]
    if engine not in ("dts", "automation") or scenario not in SCENARIOS:
        raise DemoError("Unsupported engine or scenario")
    with connect() as db:
        db.execute("INSERT OR IGNORE INTO runs VALUES (?,?,?,?,NULL,NULL)",
                   (run, engine, scenario, time.time()))
    info = run_info(run)
    if (info["engine"], info["scenario"]) != (engine, scenario):
        raise DemoError("Run id already belongs to a different input")
    return record(run, "begin", {"run": run, "scenario": scenario, "request": REQUEST})


def ai_json(system, data):
    token = credential().get_token("https://cognitiveservices.azure.com/.default")
    with OpenAI(base_url=MODEL_URL, api_key=token.token, max_retries=0, timeout=90) as client:
        response = client.chat.completions.create(
            model=MODEL, messages=[{"role": "system", "content": system},
                                   {"role": "user", "content": json.dumps(data)}],
            response_format={"type": "json_object"}, max_completion_tokens=3000,
            reasoning_effort="low",
        )
    return json.loads(response.choices[0].message.content)


def interpret(data):
    run_info(data["run"])
    result = ai_json(
        "Extract the purchase request. Return JSON with quantity (integer), spec, deadline "
        "(YYYY-MM-DD), original_total_cents (integer), max_increase_percent (integer).", REQUEST)
    expected = {"quantity": 200, "spec": "M8 steel bolts", "deadline": "2026-12-11",
                "original_total_cents": 200000, "max_increase_percent": 8}
    for key in ("quantity", "deadline", "original_total_cents", "max_increase_percent"):
        if result.get(key) != expected[key]:
            raise DemoError(f"AI extraction failed the fixed scenario contract: {key}")
    return record(data["run"], "interpret", result)


def canonical(scenario, supplier):
    return {"supplier": supplier, "spec": "M8 steel bolts", "stock": 300,
            "unit_cents": (1110 if scenario in ("approval", "stale") else 1040)
            + (30 if supplier == "B" else 0),
            "shipping_cents": 2000, "delivery": "2026-12-11", "version": 1}


def quote(data):
    run, supplier = data["run"], data["supplier"]
    if supplier not in ("A", "B"):
        raise DemoError("Unknown supplier")
    info = run_info(run)
    with connect() as db:
        db.execute("INSERT INTO attempts VALUES (?,?,1) ON CONFLICT(run,supplier) "
                   "DO UPDATE SET count=count+1", (run, supplier))
        count = db.execute("SELECT count FROM attempts WHERE run=? AND supplier=?",
                           (run, supplier)).fetchone()[0]
    record(run, "quote-attempt", {"supplier": supplier, "attempt": count})
    if info["scenario"] == "retry" and supplier == "B" and count == 1:
        raise TransientSupplierError("Synthetic supplier B transient failure; retry this activity")
    q = canonical(info["scenario"], supplier)
    if supplier == "A":
        raw = {"vendor": "A", "item": q["spec"], "available": q["stock"],
               "each_usd": q["unit_cents"] / 100, "freight_usd": 20,
               "arrives": q["delivery"], "revision": 1}
    else:
        raw = {"supplier_code": "B", "description": q["spec"], "inventory": str(q["stock"]),
               "price": {"cents": q["unit_cents"], "freight_cents": 2000},
               "delivery_date": q["delivery"], "revision": 1}
    return record(run, "quote", raw)


def normalize(data):
    run = data["run"]
    info = run_info(run)
    generated = ai_json(
        "Write a small Python function normalize(rows) for these two fictional supplier "
        "schemas. Return JSON with code (Python source only). Return a list of dictionaries "
        "with supplier, spec, stock (int), unit_cents (int), shipping_cents (int), delivery, "
        "version (int). USD to cents uses round. No I/O, network, imports or extra output.",
        data["quotes"])
    code = generated["code"]
    group = sandbox_group()
    # No credentials are placed in the generated-code sandbox.
    box = group.begin_create_sandbox(
        disk="python-3.13", auto_suspend_seconds=60, labels={"purpose": "rescue-adapter"},
        egress_policy=EgressPolicy(default_action="Deny"),
    ).result()
    box_id = box.sandbox_id
    try:
        box.write_file("/tmp/offers.json", json.dumps(data["quotes"]))
        box.write_file("/tmp/adapter.py", code + "\n\nimport json\n"
                       "print(json.dumps(normalize(json.load(open('/tmp/offers.json')))))\n")
        result = box.exec("timeout 10s python3 -I /tmp/adapter.py")
        if result.exit_code != 0:
            raise DemoError(f"Generated adapter failed: {result.stderr[:500]}")
        offers = json.loads(result.stdout)
        expected = [canonical(info["scenario"], s) for s in ("A", "B")]
        if sorted(offers, key=lambda x: x["supplier"]) != expected:
            raise DemoError("Sandbox adapter output does not match the supplier contract")
        return record(run, "sandbox", {"sandbox_id": box_id, "code": code,
                                      "exit_code": result.exit_code, "offers": offers})
    finally:
        box.delete()


def proposal_hash(proposal):
    return hashlib.sha256(json.dumps(proposal, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cost(data):
    run = data["run"]
    run_info(run)
    valid = [q for q in data["offers"] if q["spec"] == "M8 steel bolts"
             and q["stock"] >= 200 and q["delivery"] <= "2026-12-11"]
    if not valid:
        raise DemoError("No matching supplier; no reservation was made")
    offer = min(valid, key=lambda q: q["unit_cents"] * 200 + q["shipping_cents"])
    total = offer["unit_cents"] * 200 + offer["shipping_cents"]
    proposal = {"run": run, "offer": offer, "quantity": 200, "total_cents": total,
                "approval_required": total * 100 > 200000 * 108}
    proposal["hash"] = proposal_hash(proposal)
    with connect() as db:
        db.execute("UPDATE runs SET proposal=? WHERE id=?", (json.dumps(proposal), run))
    return record(run, "cost", proposal)


def explain(data):
    proposal = data["proposal"]
    result = ai_json(
        "Explain this fictional purchasing decision in one short sentence. "
        "The deterministic approval_required flag is authoritative. "
        "Return JSON with explanation only.", proposal)
    return record(data["run"], "explanation", result)


def approve(data):
    run = data["run"]
    info = run_info(run)
    if not info["proposal"]:
        raise DemoError("No proposal exists")
    proposal = json.loads(info["proposal"])
    if data["hash"] != proposal["hash"] or time.time() - info["created"] > 1800:
        raise DemoError("Approval is stale or belongs to a different proposal")
    if not isinstance(data["approved"], bool):
        raise DemoError("approved must be boolean")
    approval = {"hash": data["hash"], "approved": data["approved"]}
    with connect() as db:
        db.execute("UPDATE runs SET approval=? WHERE id=?", (json.dumps(approval), run))
    return record(run, "approval", approval)


def commit(data):
    run = data["run"]
    operation = f"{run}:reserve"
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT result FROM reservations WHERE operation=?", (operation,)).fetchone()
        if existing:
            return json.loads(existing[0])
        info = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
        if not info or not info["proposal"]:
            raise DemoError("No proposal exists")
        proposal = json.loads(info["proposal"])
        if data["hash"] != proposal["hash"]:
            raise DemoError("Proposal hash mismatch")
        if time.time() - info["created"] > 1800:
            raise DemoError("Quote expired; start a fresh run")
        if proposal["approval_required"]:
            approval = json.loads(info["approval"] or "null")
            if approval != {"hash": proposal["hash"], "approved": True}:
                raise DemoError("Matching human approval is required")
        fresh = canonical(info["scenario"], proposal["offer"]["supplier"])
        if info["scenario"] == "stale":
            fresh["stock"] = 0
        if fresh != proposal["offer"]:
            raise DemoError("Supplier changed during approval. No reservation was made.")
        result = {"status": "reserved", "operation": operation,
                  "supplier": fresh["supplier"], "quantity": 200,
                  "total_cents": proposal["total_cents"], "proposal_hash": proposal["hash"]}
        db.execute("INSERT INTO reservations VALUES (?,?,?,?)",
                   (operation, run, proposal["hash"], json.dumps(result)))
    return record(run, "commit", result)


def status(data):
    info = run_info(data["run"])
    with connect() as db:
        events = [dict(r) for r in db.execute("SELECT at,step,detail FROM trace WHERE run=? ORDER BY at",
                                            (data["run"],))]
        reservations = [json.loads(r[0]) for r in db.execute(
            "SELECT result FROM reservations WHERE run=?", (data["run"],))]
    for event in events:
        event["detail"] = json.loads(event["detail"])
    return {"run": info, "events": events, "reservations": reservations}


OPERATIONS = {f.__name__: f for f in (begin, interpret, quote, normalize, cost, explain,
                                      approve, commit, status)}
