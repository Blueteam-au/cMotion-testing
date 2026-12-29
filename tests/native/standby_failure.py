#!/usr/bin/env python3
"""Stop only a fresh destination lab agent before any checkpoint restore.

Run on worker-a with the controller journal, kubectl, crictl and a current
owner on worker-b. This destructive fault test is for a disposable lab only.
"""
import argparse
import json
from pathlib import Path
import subprocess as sp
import time

from trial import get, kube, owner, read_json, require, verify_pod, verify_state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--journal", required=True, type=Path)
    args = parser.parse_args()
    path = args.journal / "native.json"
    before = read_json(path)
    src = owner(before)
    require(src["Node"] == "worker-b", "start on worker-b")
    verify_pod(src)
    cmd = [args.plugin, "move", "pod/" + src["Name"], "--to", "worker-a",
           "-n", "cmotion-lab", "--journal", str(args.journal)]
    if src["Persistent"]:
        cmd.append("--include-volumes")
    process = sp.Popen(cmd, stdout=sp.DEVNULL)
    hit = False
    while process.poll() is None:
        j = read_json(path)
        if j["Tx"] == before["Tx"] or j["Phase"] != "Copying":
            time.sleep(0.002)
            continue
        dest = j["Target"]
        require(dest["Node"] == "worker-a" and dest["Name"] == "ledger-" + j["Tx"][:12],
                "wrong destination")
        cid = dest["Container"].removeprefix("containerd://")
        info = json.loads(sp.check_output(["crictl", "inspect", cid]))["status"]
        labels = info["labels"]
        require(info["id"] == cid and labels["io.kubernetes.pod.uid"] == dest["UID"] and
                labels["io.kubernetes.pod.namespace"] == "cmotion-lab" and
                labels["io.kubernetes.container.name"] == "agent", "agent identity mismatch")
        active = read_json(path)
        require(active["Tx"] == j["Tx"] and active["Phase"] == "Copying", "missed pre-copy")
        sp.run(["crictl", "stop", "--timeout", "0", cid], check=True)
        hit = True
        break
    result = process.wait(timeout=120)
    after = read_json(path)
    require(hit and result != 0 and after["Phase"] == "RolledBack", "expected rollback")
    require(owner(after) == src and after["HoldMS"] == 0, "unexpected owner or traffic hold")
    verify_pod(src)
    require(get(dest["Name"])["status"]["phase"] == "Failed", "standby still running")
    for _ in range(60):
        row = json.loads(kube("logs", "witness").splitlines()[-1])
        if row["owner"] == src["UID"] and row["state"]["Count"] > after["State"]["Count"]:
            verify_state(row["state"], before["State"])
            print(after["Tx"], after["Phase"], after["RecoveryMS"], row["state"]["Count"])
            return
        time.sleep(0.2)
    raise RuntimeError("no continued writes after standby failure")


if __name__ == "__main__":
    main()
