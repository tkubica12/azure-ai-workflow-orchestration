"""A deterministic SDK orchestrator backed by Azure Durable Task Scheduler."""

import json
import logging
import os
import signal
import threading
from datetime import timedelta
from urllib.request import Request, urlopen

from durabletask import task
from durabletask.azuremanaged.client import DurableTaskSchedulerClient
from durabletask.azuremanaged.worker import DurableTaskSchedulerWorker

from demo import SCHEDULER, credential


def client():
    return DurableTaskSchedulerClient(host_address=SCHEDULER, taskhub="rescue",
                                     token_credential=credential())


def invoke(operation, data):
    req = Request(os.environ.get("TOOLS_URL", "http://127.0.0.1:8080") + "/tools/" + operation,
                  data=json.dumps(data).encode(), method="POST",
                  headers={"Content-Type": "application/json",
                           "Authorization": "Bearer " + os.environ["DEMO_KEY"]})
    with urlopen(req, timeout=240) as response:
        return json.load(response)


def begin(_ctx, data):
    return invoke("begin", data)


def interpret(_ctx, data):
    return invoke("interpret", data)


def quote(_ctx, data):
    return invoke("quote", data)


def normalize(_ctx, data):
    return invoke("normalize", data)


def cost(_ctx, data):
    return invoke("cost", data)


def explain(_ctx, data):
    return invoke("explain", data)


def commit(_ctx, data):
    return invoke("commit", data)


def rescue(ctx: task.OrchestrationContext, data):
    run = data["run"]
    retry = task.RetryPolicy(first_retry_interval=timedelta(seconds=2), max_number_of_attempts=3)
    yield ctx.call_activity(begin, input=data)
    yield ctx.call_activity(interpret, input={"run": run}, retry_policy=retry)
    quotes = yield task.when_all([
        ctx.call_activity(quote, input={"run": run, "supplier": s}, retry_policy=retry)
        for s in ("A", "B")
    ])
    normalized = yield ctx.call_activity(normalize, input={"run": run, "quotes": quotes},
                                         retry_policy=retry)
    proposal = yield ctx.call_activity(cost, input={"run": run, "offers": normalized["offers"]})
    yield ctx.call_activity(explain, input={"run": run, "proposal": proposal}, retry_policy=retry)
    if proposal["approval_required"]:
        ctx.set_custom_status({"phase": "waiting-for-approval", "proposal": proposal})
        approval = ctx.wait_for_external_event("approval")
        expiry = ctx.create_timer(timedelta(minutes=20))
        winner = yield task.when_any([approval, expiry])
        if winner == expiry:
            return {"status": "expired", "run": run}
        expiry.cancel()
        answer = approval.get_result()
        if answer != {"hash": proposal["hash"], "approved": True}:
            return {"status": "rejected", "run": run}
    ctx.set_custom_status({"phase": "committing", "proposal": proposal})
    result = yield ctx.call_activity(commit, input={"run": run, "hash": proposal["hash"]},
                                     retry_policy=retry)
    ctx.set_custom_status({"phase": "done"})
    return result


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    with DurableTaskSchedulerWorker(
        host_address=SCHEDULER, taskhub="rescue", token_credential=credential(),
    ) as worker:
        worker.add_orchestrator(rescue)
        for activity in (begin, interpret, quote, normalize, cost, explain, commit):
            worker.add_activity(activity)
        worker.start()
        print("Rescue worker ready", flush=True)
        stopped.wait(timeout=1500)
