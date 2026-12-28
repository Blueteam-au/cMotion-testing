"""Observe a frozen receiver in the two-guest lab. Deliberately extends the outage."""
import argparse
import json
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

from check import snapshot


def read_json(*cmd):
    return json.loads(subprocess.check_output(cmd, timeout=10))


def lab():
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    if cfg["hook"] != "/root/lab/handoff.py" or not cfg["migration"].get("stageStopped"):
        raise RuntimeError("requires the disposable lab with stageStopped enabled")
    return cfg


def control(name):
    cfg = lab()
    if cfg["node"] != "a":
        raise RuntimeError("expected lab controller")
    state = read_json("c4-migrate", "status")
    if state.get("active") or state.get("stopped", {}).get(name):
        raise RuntimeError("choose a running lab workload with no active migration")
    target = "a" if state["owners"][name]["node"] == "b" else "b"
    address = cfg["nodes"]["a"]["address"]
    port = cfg["workloads"][name]["port"] + 10000
    before = snapshot(address, port)
    # Pause only this test's controller between its staged receipt and its
    # second fence check. It remains solely responsible for signalling Docker.
    with subprocess.Popen(["c4-migrate", "move", name, target], text=True,
                          stderr=subprocess.PIPE, stdout=subprocess.DEVNULL) as process:
        witnessed = False
        for line in process.stderr:
            event = json.loads(line)
            if event.get("phase") != "staged":
                if "error" in event:
                    print(event, file=sys.stderr)
                continue
            process.send_signal(signal.SIGSTOP)
            try:
                print(json.dumps({"node": target, "id": event["id"]}), flush=True)
                if select.select([sys.stdin], [], [], 10)[0]:
                    witnessed = sys.stdin.readline().strip() == "observed"
            finally:
                process.send_signal(signal.SIGCONT)
        if process.wait() != 0 or not witnessed:
            raise RuntimeError("stopped migration not observed, check c4-migrate status")
    end = read_json("c4-migrate", "status")
    if end.get("active") or end["owners"][name]["node"] != target or end["last"]["phase"] != "committed":
        raise RuntimeError("unexpected durable outcome")
    if before != snapshot(address, port):
        raise RuntimeError("process or volume changed during the idle migration")
    print("same process identity, sequence, RAM and disk after resuming", flush=True)


def observe(name, job):
    cfg = lab()
    reservation = json.loads(Path("/var/lib/c4-migrate/worker/active.json").read_text())
    if (reservation["id"] != job or reservation["target"]["node"] != cfg["node"]
            or reservation["workload"] != name or not reservation["stageStopped"]):
        raise RuntimeError("wrong receiver")
    app = read_json("docker", "--host", "unix:///run/docker.sock", "inspect", "c4m-app-" + name)[0]
    if app["Config"]["Labels"]["au.blueteam.c4-migrate.generation"] != job:
        raise RuntimeError("wrong generation")
    pid = app["State"]["Pid"]
    started = time.monotonic()
    samples = []
    unit = f"c4-migrate-pages-{job}.service"
    while True:
        fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
        if fields["State"].split()[0] != "T":
            raise RuntimeError("missed stopped window")
        samples.append(int(fields["VmRSS"].split()[0]))
        elapsed = time.monotonic() - started
        if elapsed >= 1:
            substate = subprocess.check_output(["systemctl", "show", "--value", "-p", "SubState", unit], text=True)
            if substate.strip() == "exited":
                break
            if elapsed >= 5:
                raise RuntimeError("local loading did not complete while frozen")
        time.sleep(.05)
    print(f"receiver stayed stopped for {elapsed:.3f}s across {len(samples)} samples, "
          f"RSS {samples[0]} to {samples[-1]} KiB, local page load completed", flush=True)


def drive(config, name):
    ssh = ["ssh", "-T", "-F", str(config), "-oBatchMode=yes"]
    probe = ["python3", "-B", "/root/lab/witness.py", "--workload", name]
    with subprocess.Popen([*ssh, "a", *probe, "--controller"], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        reply = json.loads(child.stdout.readline())
        if reply["node"] not in ("a", "b") or len(reply["id"]) != 32 or not reply["id"].isalnum():
            raise RuntimeError("invalid lab job")
        try:
            subprocess.run([*ssh, reply["node"], *probe, "--observe", reply["id"]], check=True, timeout=9)
        except BaseException:
            child.communicate("failed\n", timeout=40)
            raise
        output, _ = child.communicate("observed\n", timeout=40)
        if child.returncode != 0:
            raise RuntimeError("lab controller failed")
        print(output, end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workload", choices=("demo", "sqlite", "bulk"), default="demo")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ssh-config", type=Path)
    mode.add_argument("--controller", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--observe", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.controller:
        control(args.workload)
    elif args.observe:
        observe(args.workload, args.observe)
    else:
        drive(args.ssh_config, args.workload)
