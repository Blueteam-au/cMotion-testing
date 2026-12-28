"""Interrupt only the migration started here. Never run on a production host."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from check import snapshot


def status():
    return json.loads(subprocess.check_output(["c4-migrate", "status"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("preparing", "stopped", "restoring", "staged", "cleaning"))
    parser.add_argument("--workload", choices=("demo", "sqlite", "bulk"), default="demo")
    args = parser.parse_args()
    phase, name = args.phase, args.workload
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    label = "c4-lab" if name == "demo" else "c4-lab-" + name
    if cfg["node"] != "a" or cfg["hook"] != "/root/lab/handoff.py" or not Path("/run", label + ".sock").is_socket():
        sys.exit("only available on the disposable lab controller")
    host = cfg["nodes"]["a"]["address"]
    source = status()["owners"][name]["node"]
    target = "a" if source == "b" else "b"
    before = snapshot(host, cfg["workloads"][name]["port"] + 10000)
    with subprocess.Popen(["c4-migrate", "move", name, target],
                          stderr=subprocess.PIPE, text=True) as move:
        for line in move.stderr:
            print(line, end="", flush=True)
            event = json.loads(line)
            if event.get("phase") == phase:
                move.kill()
                move.wait(timeout=3)
                break
        else:
            sys.exit("did not reach requested phase")
    active = status()["active"]
    if active["phase"] != phase or active["id"] != event["id"]:
        sys.exit("interruption did not occur at the requested phase")
    if subprocess.run(["c4-migrate", "check", name, source if phase == "cleaning" else target]).returncode == 0:
        sys.exit("admission check passed while recovery pending")
    print(json.dumps({"job": active["id"], "source": source, "before": before}))
    print("The job is interrupted. Run c4-migrate recover on this controller.")


if __name__ == "__main__":
    main()
