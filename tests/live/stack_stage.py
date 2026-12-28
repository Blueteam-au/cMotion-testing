"""Test only. Interrupt a disposable project before or after its commit decision."""
import json
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

from stack_check import inspect, request, require
from stack_config import HIGH_WRITE, PORTS


def check_lab(node, project):
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    require(project in ("pocket", *HIGH_WRITE) and cfg["node"] == node and cfg["hook"] == "/root/lab/handoff.py"
            and cfg["migration"]["stageStopped"], "disposable lab only")
    return sorted(cfg["workloads"][project]["compose"]["services"])


def check_decision(status, node, project="pocket", rollback=False):
    job = status["active"]
    phase, owner = ("reverting", job["from"]) if rollback else ("committing", job["to"])
    require(job["phase"] == phase and job["workload"] == project
            and status["owners"][project] == owner and owner["node"] == node
            and job["to"]["generation"] == job["id"], "missing durable activation decision")


def lose_activation(project):
    check_lab("a", project)
    status = json.loads(subprocess.check_output(["c4-migrate", "status"]))
    require(not status.get("active"), "another transaction in progress")
    target = "a" if status["owners"][project]["node"] == "b" else "b"
    marker = Path("/run/c4-lab-drop-activate")
    marker.touch(exist_ok=False)
    try:
        move = subprocess.run(["c4-migrate", "move", project, target], stdout=subprocess.DEVNULL)
        require(move.returncode != 0 and not marker.exists(), "activation fault did not fire")
    finally:
        marker.unlink(missing_ok=True)
    confirm_writes(project, target, rollback=False)


def confirm_writes(project, target, rollback):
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
    subprocess.run(["c4-migrate", "recover"], check=True, stdout=subprocess.DEVNULL)
    print(json.dumps({"id": pending["active"]["id"], "node": target,
                      "first": first, "last": current["seq"]}))


def control(project, drop):
    check_lab("a", project)
    status = json.loads(subprocess.check_output(["c4-migrate", "status"]))
    require(not status.get("active"), "another transaction in progress")
    target = "a" if status["owners"][project]["node"] == "b" else "b"
    witnessed = False
    with subprocess.Popen(["c4-migrate", "move", project, target], text=True,
                          stderr=subprocess.PIPE, stdout=subprocess.DEVNULL) as move:
        for line in move.stderr:
            event = json.loads(line)
            if event.get("phase") != "staged":
                print(line, file=sys.stderr, end="", flush=True)
                continue
            move.send_signal(signal.SIGSTOP)
            try:
                print(line, file=sys.stderr, end="", flush=True)
                print(json.dumps({"node": target, "id": event["id"]}), flush=True)
                if select.select([sys.stdin], [], [], 4)[0]:
                    witnessed = sys.stdin.readline().strip() == "all-stopped"
            finally:
                if witnessed:
                    move.kill()
                else:
                    move.send_signal(signal.SIGCONT)
        require(move.wait() == -signal.SIGKILL and witnessed, "failed to interrupt controller")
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


def interrupt(ssh, output, project, drop):
    cmd = ["python3", "-B", "lab/stack_stage.py"]
    with (output / "events.jsonl").open("w") as err, subprocess.Popen(
            [*ssh, "a", *cmd, "control-drop" if drop else "control", project],
            text=True, stdout=subprocess.PIPE, stdin=subprocess.PIPE,
            stderr=err) as ctl:
        ready = json.loads(ctl.stdout.readline())
        require(ready["node"] in ("a", "b") and len(ready["id"]) == 32 and ready["id"].isalnum(), "invalid job")
        proof = subprocess.check_output([*ssh, ready["node"], *cmd, "observe", project, ready["id"]], timeout=3)
        stopped = json.loads(proof)
        require(len(stopped) == 5, "missing frozen services")
        (output / "frozen.json").write_text(json.dumps({**ready, "stopped": stopped}))
        print("witnessed every receiver stopped, interrupting controller", flush=True)
        ctl.stdin.write("all-stopped\n")
        ctl.stdin.flush()
        require(ctl.wait(timeout=150) == 0, "failed to recover interrupted job")
        if drop:
            return json.loads(ctl.stdout.readline())


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("control", "control-drop"):
        control(sys.argv[2], sys.argv[1] == "control-drop")
    elif len(sys.argv) == 3 and sys.argv[1] == "lose-activation":
        lose_activation(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == "observe":
        observe(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit("use stack_check.py pocket --interrupt-staged")
