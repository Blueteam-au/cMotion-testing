#!/usr/bin/env python3
"""Disconnect the destination agent stream during pre-copy in the dedicated lab."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import time

from trial import get, kube, owner, read_json, require, verify_pod, verify_state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--journal", type=Path, required=True)
    args = parser.parse_args()
    record = args.journal / "native.json"
    j = read_json(record)
    source = owner(j)
    verify_pod(source)
    dest = "worker-a" if source["Node"] == "worker-b" else "worker-b"
    original = json.loads(kube("logs", "witness").splitlines()[-1])
    cmd = [args.plugin, "move", "pod/" + source["Name"], "-n", "cmotion-lab",
           "--journal", str(args.journal), "--to", dest]
    if source["Persistent"]:
        cmd.append("--include-volumes")
    controller = sp.Popen(cmd, stdout=sp.DEVNULL)
    hit = False
    while controller.poll() is None:
        state = read_json(record)
        if state["Phase"] == "Copying" and state["Tx"] != j["Tx"]:
            # Only stop this controller's kubectl subprocess. The agent must
            # remain reachable on a fresh stream to confirm retirement.
            children = Path(f"/proc/{controller.pid}/task").glob("*/children")
            for path in children:
                try:
                    pids = path.read_text().split()
                except FileNotFoundError:
                    continue
                for pid in pids:
                    try:
                        fd = os.pidfd_open(int(pid))
                    except ProcessLookupError:
                        continue
                    try:
                        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                        expected = [b"exec", b"-i", state["Target"]["Name"].encode(),
                                    b"--", b"/motion", b"bridge", b""]
                        if argv[-7:] == expected and os.path.basename(argv[0]) == b"kubectl":
                            signal.pidfd_send_signal(fd, signal.SIGKILL)
                            hit = True
                            break
                    except (FileNotFoundError, ProcessLookupError):
                        pass
                    finally:
                        os.close(fd)
                if hit:
                    break
        if hit:
            break
        time.sleep(0.005)
    result = controller.wait(timeout=100)
    after = read_json(record)
    require(hit and result != 0 and after["Phase"] == "RolledBack", "disconnect did not roll back")
    require(owner(after) == source and after["HoldMS"] == 0, "wrong recovery owner or hold")
    verify_pod(source)
    require(get(after["Target"]["Name"])["status"]["phase"] == "Succeeded", "candidate still live")
    for _ in range(50):
        row = json.loads(kube("logs", "witness").splitlines()[-1])
        if row["owner"] == source["UID"] and row["state"]["Count"] > original["state"]["Count"]:
            verify_state(row["state"], original["state"])
            print(after["Tx"], after["Phase"], after["RecoveryMS"], row["state"]["Count"])
            return
        time.sleep(0.2)
    raise RuntimeError("no continued writes after disconnect")


if __name__ == "__main__":
    main()
