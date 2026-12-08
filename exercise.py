"""Run real DTS retry, approval/recovery and stale-stock demonstrations in Azure."""

import json
import time
import uuid
from pathlib import Path

from dts import client
from manage import approve_run, call, capture, worker


def wait(run, predicate, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client().get_orchestration_state(run)
        if state and predicate(state):
            return state
        if state and state.runtime_status.name == "FAILED":
            raise RuntimeError(str(state.failure_details))
        time.sleep(2)
    raise TimeoutError(run)


def start(scenario):
    run = "dts-" + scenario + "-" + uuid.uuid4().hex[:8]
    client().schedule_new_orchestration("rescue", instance_id=run,
                                        input={"run": run, "engine": "dts", "scenario": scenario})
    return run


if __name__ == "__main__":
    retry = start("retry")
    wait(retry, lambda state: state.runtime_status.name == "COMPLETED")
    capture(retry)

    recovery = start("approval")
    wait(recovery, lambda state: "waiting-for-approval" in (state.serialized_custom_status or ""))
    capture(recovery)
    before = call("status", {"run": recovery})
    worker("crash")
    crashed_at = time.time()
    approve_run(recovery, True)
    time.sleep(5)
    while_stopped = call("status", {"run": recovery})
    assert not while_stopped["reservations"], "No worker must mean no ERP write"
    worker("restart")
    restarted_at = time.time()
    wait(recovery, lambda state: state.runtime_status.name == "COMPLETED")
    after = call("status", {"run": recovery})
    assert len(after["reservations"]) == 1
    assert sum(e["step"] == "sandbox" for e in after["events"]) == 1, "Replay must reuse the adapter result"
    capture(recovery)
    Path("evidence/recovery.json").write_text(json.dumps({
        "run": recovery, "crashed_at": crashed_at, "restarted_at": restarted_at,
        "before": before, "while_worker_stopped": while_stopped, "after": after,
    }, indent=2))

    stale = start("stale")
    wait(stale, lambda state: "waiting-for-approval" in (state.serialized_custom_status or ""))
    approve_run(stale, True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        state = client().get_orchestration_state(stale)
        if state.runtime_status.name == "FAILED":
            break
        time.sleep(2)
    else:
        raise TimeoutError(stale)
    assert not call("status", {"run": stale})["reservations"]
    capture(stale)
    print(json.dumps({"retry": retry, "recovery": recovery, "stale": stale}, indent=2))
