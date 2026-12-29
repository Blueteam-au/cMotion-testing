"""Test only. Interrupt a disposable project before or after its commit decision."""
import json
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time

from stack_check import inspect, request, require
from stack_config import HIGH_WRITE, PORTS

BEFORE_COMMIT = ("preparing", "holding", "stopping", "stopped", "restoring")
AFTER_COMMIT = ("committing", "cleaning")


def check_lab(node, project):
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    require(project in ("pocket", *HIGH_WRITE) and cfg["node"] == node and cfg["hook"] == "/root/lab/handoff.py"
            and cfg["migration"]["stageStopped"], "disposable lab only")
    return sorted(cfg["workloads"][project]["compose"]["services"])


def guarded():
    return json.loads(Path("/etc/c4-migrate/config.json").read_text())["migration"].get("autoRecover", False)


def wait_for_guard(job_id, project, owner, phase="staged"):
    deadline = time.monotonic() + 135
    while time.monotonic() < deadline:
        state = json.loads(subprocess.check_output(["c4-migrate", "status"], timeout=5))
        if state.get("active"):
            require(state["active"]["id"] == job_id, "unexpected replacement transaction")
            time.sleep(.05)
            continue
        receipt = state["last"]
        outcome = "committed" if phase in AFTER_COMMIT else "rolled-back"
        require(receipt["id"] == job_id and receipt["phase"] == outcome
                and receipt.get("guardPhase") == phase and state["owners"][project] == owner,
                "guard did not preserve the durable generation")
        return
    raise RuntimeError("guard recovery incomplete, inspect status and the guard unit")


def pace_witness(job, stats, now_ms, released):
    """Distinguish a confirmed release from simple lease expiry."""
    seen = re.search(r"value=<([a-f0-9]{32})_(\d+)_(\d+)_(\d+)>", stats)
    require(seen and seen[1] == job, "wrong ingress job")
    expiry, delay, step = map(int, seen.groups()[1:])
    require(1 <= step < 16, "invalid progressive round")
    if released:
        require(expiry == delay == 0, "guard did not clear the lease")
    else:
        require(0 < expiry - now_ms <= 30000 and 0 < delay <= 250, "no active pacing lease")
    return step


def inspect_lease(project, job, released):
    from handoff import admin
    reply = admin(f"/run/c4-lab-{project}.sock", "experimental-mode on;get var proc.pace")
    return pace_witness(job, reply, time.time_ns() // 1000000, released)


def interrupt_phase(project, phase):
    """Kill only the disposable child at a durable transition and require guard replay."""
    check_lab("a", project)
    paced = phase == "paced"
    if paced:
        phase = "preparing"
    require(guarded() and phase in BEFORE_COMMIT + AFTER_COMMIT, "requires guard and known phase")
    status = json.loads(subprocess.check_output(["c4-migrate", "status"]))
    require(not status.get("active"), "another transaction in progress")
    owner = status["owners"][project]
    target = "a" if owner["node"] == "b" else "b"
    job = None
    with subprocess.Popen(["c4-migrate", "move", project, target], text=True,
                          stderr=subprocess.PIPE, stdout=subprocess.DEVNULL) as move:
        for line in move.stderr:
            # An in-flight hook can inherit stderr and emit diagnostics after
            # its parent dies. Preserve the output without parsing it as a phase.
            if job is not None or not line.startswith("{"):
                print(line, file=sys.stderr, end="", flush=True)
                continue
            event = json.loads(line)
            # For pre-copy wait until at least one layer is durable.
            if (event.get("phase") == phase and event["workload"] == project
                    and (phase != "preparing" or "sample" in event)
                    and (not paced or event["sample"].get("paceDelayMs"))):
                job = event["id"]
                if paced:
                    step = inspect_lease(project, job, released=False)
                move.kill()
            print(line, file=sys.stderr, end="", flush=True)
        require(job and move.wait() == -signal.SIGKILL, "missed requested interruption")
    if phase in AFTER_COMMIT:
        owner = {**owner, "node": target, "generation": job}
    wait_for_guard(job, project, owner, phase)
    proof = {"id": job, "phase": phase, "node": owner["node"]}
    if paced:
        proof.update(leasedRound=step, releasedRound=inspect_lease(project, job, released=True))
        require(proof["releasedRound"] >= step, "release predates the observed lease")
    print(json.dumps(proof))


def check_decision(status, node, project="pocket", rollback=False):
    job = status["active"]
    phase, owner = ("reverting", job["from"]) if rollback else ("committing", job["to"])
    require(job["phase"] == phase and job["workload"] == project
            and status["owners"][project] == owner and owner["node"] == node
            and job["to"]["generation"] == job["id"], "missing durable activation decision")


def lose_activation(project):
    check_lab("a", project)
    auto = guarded()
    status = json.loads(subprocess.check_output(["c4-migrate", "status"]))
    require(not status.get("active"), "another transaction in progress")
    target = "a" if status["owners"][project]["node"] == "b" else "b"
    marker = Path("/run/c4-lab-drop-activate")
    witness = marker.with_suffix(".proof")
    require(not witness.exists(), "stale activation proof")
    marker.touch(exist_ok=False)
    try:
        if auto:
            marker.write_text("observe-" + project)
        move = subprocess.run(["c4-migrate", "move", project, target], stdout=subprocess.DEVNULL)
        require(move.returncode != 0 and not marker.exists(), "activation fault did not fire")
        if auto:
            proof = json.loads(witness.read_text())
            owner = {**status["owners"][project], "node": target, "generation": proof["id"]}
            wait_for_guard(proof["id"], project, owner, "committing")
            print(json.dumps(proof))
            return
    finally:
        marker.unlink(missing_ok=True)
        witness.unlink(missing_ok=True)
    confirm_writes(project, target, rollback=False)


def observe_writes(project, target, rollback):
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    address = cfg["nodes"]["a"]["address"]
    pending = json.loads(subprocess.check_output(["c4-migrate", "status"]))
    check_decision(pending, target, project, rollback)
    # Require real acknowledged operations on the chosen owner before replaying
    # activation. A stale source checkpoint would lose these operations.
    first = None
    for _ in range(40):
        route, current = request(address, PORTS[project] + 10000, "/all")
        require(route == target, "wrong route after dropped acknowledgement")
        if first is None:
            first = current["seq"]
        if current["seq"] >= first + 3:
            break
        time.sleep(.05)
    else:
        raise RuntimeError("no writes during uncertain activation")
    return {"id": pending["active"]["id"], "node": target, "first": first, "last": current["seq"]}


def confirm_writes(project, target, rollback):
    proof = observe_writes(project, target, rollback)
    recover_interrupted()
    print(json.dumps(proof))


def control(project, drop, delay_ms=0):
    check_lab("a", project)
    auto = guarded()
    require(0 <= delay_ms <= 10000 and not (auto and delay_ms),
            "delayed recovery requires manual recovery")
    status = json.loads(subprocess.check_output(["c4-migrate", "status"]))
    require(not status.get("active"), "another transaction in progress")
    target = "a" if status["owners"][project]["node"] == "b" else "b"
    witnessed = False
    with subprocess.Popen(["c4-migrate", "move", project, target], text=True,
                          stderr=subprocess.PIPE, stdout=subprocess.DEVNULL) as move:
        for line in move.stderr:
            if witnessed or not line.startswith("{"):
                print(line, file=sys.stderr, end="", flush=True)
                continue
            event = json.loads(line)
            if event.get("phase") != "staged":
                print(line, file=sys.stderr, end="", flush=True)
                continue
            job_id = event["id"]
            move.send_signal(signal.SIGSTOP)
            try:
                print(line, file=sys.stderr, end="", flush=True)
                print(json.dumps({"node": target, "id": event["id"]}), flush=True)
                if select.select([sys.stdin], [], [], 4)[0]:
                    witnessed = sys.stdin.readline().strip() == "all-stopped"
            finally:
                if witnessed:
                    if auto and drop:
                        marker = Path("/run/c4-lab-drop-activate")
                        try:
                            marker.touch(exist_ok=False)
                        except BaseException:
                            move.send_signal(signal.SIGCONT)
                            raise
                    move.kill()
                else:
                    move.send_signal(signal.SIGCONT)
        require(move.wait() == -signal.SIGKILL and witnessed, "failed to interrupt controller")
    if auto:
        if drop:
            try:
                deadline = time.monotonic() + 125
                while marker.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                require(not marker.exists(), "guard did not attempt source activation")
                pending = json.loads(subprocess.check_output(["c4-migrate", "status"]))["active"]
                require(pending["id"] == job_id and pending.get("guardPhase") == "staged", "missing guard rollback")
                return confirm_writes(project, status["owners"][project]["node"], rollback=True)
            finally:
                marker.unlink(missing_ok=True)
        return wait_for_guard(job_id, project, status["owners"][project])
    time.sleep(delay_ms / 1000)
    if not drop:
        return recover_interrupted()
    marker = Path("/run/c4-lab-drop-activate")
    marker.touch(exist_ok=False)
    try:
        recover_interrupted(marker)
    finally:
        marker.unlink(missing_ok=True)
    confirm_writes(project, status["owners"][project]["node"], rollback=True)


def recover_interrupted(marker=None):
    for _ in range(30):
        result = subprocess.run(["c4-migrate", "recover"], capture_output=True, text=True)
        if marker and not marker.exists():
            require(result.returncode != 0, "missed rollback activation fault")
            print(result.stderr, end="", file=sys.stderr)
            return
        if result.returncode == 0:
            require(marker is None, "activation marker not consumed")
            print(result.stderr, end="", file=sys.stderr)
            return
        if "busy:" not in result.stderr:
            raise RuntimeError(result.stderr)
        time.sleep(.05)
    raise RuntimeError("controller still busy, inspect status")


def observe(project, job):
    root = Path("/var/lib/c4-migrate/worker")
    leader = json.loads((root / "active.json").read_text())
    node = leader["target"]["node"]
    services = check_lab(node, project)
    require(leader["id"] == job and leader["workload"] == project and leader["stageStopped"],
            "wrong project or reservation")
    frozen = []
    for index, name in enumerate(services):
        folder = root if index == 0 else root / f"member-{index}"
        reservation = json.loads((folder / "active.json").read_text())
        require(reservation == {**leader, "service": name}, "mismatched service reservation")
        app = inspect("container", "c4m-app-" + project + "." + name)
        require(app["Config"]["Labels"]["au.blueteam.c4-migrate.generation"] == job, "wrong generation")
        pid = app["State"]["Pid"]
        data = Path(f"/proc/{pid}/status").read_text()
        require(any(line.startswith("State:") and line.split()[1] == "T" for line in data.splitlines()),
                "receiver was not stopped")
        frozen.append(name)
    print(json.dumps(frozen))


def interrupt(ssh, output, project, drop, delay_ms=0):
    cmd = ["python3", "-B", "lab/stack_stage.py"]
    with (output / "events.jsonl").open("w") as err, subprocess.Popen(
            [*ssh, "a", *cmd, "control-drop" if drop else "control", project, str(delay_ms)],
            text=True, stdout=subprocess.PIPE, stdin=subprocess.PIPE,
            stderr=err) as ctl:
        line = ctl.stdout.readline()
        require(line, "no staged witness, see events.jsonl")
        ready = json.loads(line)
        require(ready["node"] in ("a", "b") and len(ready["id"]) == 32 and ready["id"].isalnum(), "invalid job")
        proof = subprocess.check_output([*ssh, ready["node"], *cmd, "observe", project, ready["id"]], timeout=3)
        stopped = json.loads(proof)
        require(len(stopped) == 5, "missing frozen services")
        (output / "frozen.json").write_text(json.dumps({**ready, "stopped": stopped}))
        print("witnessed every receiver stopped, interrupting controller", flush=True)
        ctl.stdin.write("all-stopped\n")
        ctl.stdin.flush()
        require(ctl.wait(timeout=165) == 0, "failed to recover interrupted job")
        if drop:
            return json.loads(ctl.stdout.readline())


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "interrupt-phase":
        interrupt_phase(sys.argv[2], sys.argv[3])
    elif len(sys.argv) in (3, 4) and sys.argv[1] in ("control", "control-drop"):
        control(sys.argv[2], sys.argv[1] == "control-drop", int(sys.argv[3]) if len(sys.argv) == 4 else 0)
    elif len(sys.argv) == 3 and sys.argv[1] == "lose-activation":
        lose_activation(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == "observe":
        observe(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit("use stack_check.py pocket --interrupt-staged")
