#!/usr/bin/env python3
"""Verify a seeded native lab using an independent client and Pod observations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess as sp
import time


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def kube(*args):
    return sp.check_output(["kubectl", "-n", "cmotion-lab", *args], timeout=30)


def read_json(path):
    return json.loads(path.read_text())


def get(name):
    return json.loads(kube("get", "pod", name, "-o", "json"))


def owner(j):
    require(j["Phase"] in ("Owned", "Committed", "RolledBack"), "unresolved journal")
    return j["Target" if j["Phase"] == "Committed" else "Source"]


def digest(b):
    return hashlib.sha256(b).hexdigest()


def replay(count):
    checksum = digest(b"")
    for seq in range(1, count + 1):
        checksum = digest(f"{checksum}/{seq}".encode())
    return checksum


def verify_state(w, first):
    require(w["ID"] == first["ID"] and w["FD"] == first["FD"], "process or FD changed")
    require(w["Persistent"] == first["Persistent"], "storage mode changed")
    require(w["Offset"] == w["Count"] * (65 if w["Persistent"] else 1), "offset mismatch")
    require(w["Digest"] == replay(w["Count"]), "independent checksum mismatch")


def verify_pod(ref):
    p = get(ref["Name"])
    s = p["status"]
    require(p["metadata"]["uid"] == ref["UID"] and p["spec"]["nodeName"] == ref["Node"],
            "wrong Pod identity or placement")
    require(s["phase"] == "Running" and any(
        c["type"] == "Ready" and c["status"] == "True" for c in s["conditions"]),
        "owner is not Ready")
    ctr, = s["containerStatuses"]
    require(ctr["containerID"] == ref["Container"] and ctr["restartCount"] == 0,
            "unexpected restart")


def usage(name):
    stat = kube("exec", name, "--", "cat", "/sys/fs/cgroup/cpu.stat",
                "/sys/fs/cgroup/memory.peak").decode().splitlines()
    return int(dict(row.split() for row in stat[:-1])["usage_usec"]), int(stat[-1])


def move(args, j, phase):
    src = owner(j)
    target = "worker-b" if src["Node"] == "worker-a" else "worker-a"
    cmd = [args.plugin, "move", "pod/" + src["Name"], "-n", "cmotion-lab",
           "--to", target, "--journal", str(args.journal)]
    if src["Persistent"]:
        cmd.append("--include-volumes")
    record = args.journal / "native.json"
    process = sp.Popen(cmd, stdout=sp.DEVNULL)
    interrupted = False
    if phase:
        while process.poll() is None:
            active = read_json(record)
            if (active["Tx"] != j["Tx"] and active["Phase"] == phase and
                    active["Target"]["UID"]):
                process.kill()
                interrupted = True
                break
            time.sleep(0.002)
    result = process.wait(timeout=240)
    for _ in range(600):
        after = read_json(record)
        if after["Phase"] in ("Committed", "RolledBack"):
            break
        time.sleep(0.1)
    require(after["Tx"] != j["Tx"], "no new transaction")
    if phase and not interrupted and after["Phase"] == "RolledBack" and not after["HoldMS"]:
        phase = ""  # A pre-copy refusal is recorded but cannot count as an interruption.
    require(not phase or interrupted, f"missed {phase} interruption")
    require(after["Source"] == src, "source identity changed")
    if phase:
        expected = "Committed" if phase in ("Commit", "Activated") else "RolledBack"
        require(after["Phase"] == expected and after["RecoveryMS"] > 0, "guard decision")
    elif result != 0:
        require(after["Phase"] == "RolledBack" and after["Rounds"] and
                after["Rounds"][-1]["decision"] in ("stalled", "timeout", "round-limit"),
                "unexpected move failure")
    else:
        require(after["Phase"] == "Committed", "success without a commit")
    return after


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--moves", type=int, default=4)
    parser.add_argument("--interrupt", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    require(args.moves > 0, "need at least one crossing")
    args.out.mkdir(mode=0o700)
    j = read_json(args.journal / "native.json")
    initial = j["State"]
    gateway = j["Gateway"]
    client = get("witness")["metadata"]["uid"]
    phases = [""] * args.moves
    if args.interrupt:
        phases.extend(["Preparing", "Restoring", "Commit"])
    # A Running Pod alone does not demonstrate that Service routing works.
    for _ in range(120):
        logs = kube("logs", "witness")
        (args.out / "client.jsonl").write_bytes(logs)
        if logs:
            sample = json.loads(logs.splitlines()[-1])
            verify_state(sample["state"], initial)
            if sample["owner"] == owner(j)["UID"] and sample["state"]["Count"] > 0:
                break
        time.sleep(0.25)
    else:
        raise RuntimeError("no verified writes before first move")
    previous = sample["state"]["Count"]
    commits = 0
    refusals = 0
    for phase in phases:
        src = owner(j)
        verify_pod(src)
        cpu, peak = usage(src["Name"])
        j = move(args, j, phase)
        if phase in ("Restoring", "Commit") and not j["HoldMS"] and j["Phase"] == "RolledBack":
            refusals += 1
            require(refusals <= 3, "repeated pre-copy refusal before interruption")
            phases.append(phase)
            phase = ""
        current = owner(j)
        verify_pod(current)
        verify_pod(gateway)
        verify_state(j["State"], initial)
        committed = j["Phase"] == "Committed"
        commits += committed
        discard = j["Source" if committed else "Target"]
        retired = get(discard["Name"])
        require(retired["metadata"]["uid"] == discard["UID"] and
                retired["status"]["phase"] == "Succeeded", "missing source retirement")
        if committed:
            require(src["Node"] != current["Node"] and src["UID"] != current["UID"],
                    "missing relocation")
        for _ in range(60):
            logs = kube("logs", "witness")
            row = json.loads(logs.splitlines()[-1])
            if row["owner"] == current["UID"] and row["state"]["Count"] > max(
                    previous, j["State"]["Count"]):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("no verified writes on expected owner")
        previous = row["state"]["Count"]
        verify_state(row["state"], initial)
        probe = get("witness")
        require(probe["metadata"]["uid"] == client and probe["status"]["phase"] == "Running"
                and probe["status"]["containerStatuses"][0]["restartCount"] == 0,
                "client failed or restarted")
        if current["Persistent"] and committed:
            data = kube("exec", current["Name"], "--", "cat", "/data/ledger")
            require(digest(data[:j["State"]["Offset"]]) == j["DiskDigest"],
                    "restored file prefix differs from final image")
            require(data[:previous * 65].endswith((row["state"]["Digest"] + "\n").encode()),
                    "live ledger mismatch")
            if j.get("DatabaseBytes"):
                require(len(j["DatabaseDigest"]) == 64, "missing database digest")
                sql = ("BEGIN; PRAGMA integrity_check; SELECT count(*) FROM receipts; "
                       f"SELECT digest FROM receipts WHERE seq={previous}; COMMIT;")
                result = kube("exec", current["Name"], "--", "/usr/bin/sqlite3", "-readonly",
                              "-cmd", ".timeout 3000", "/data/receipts.db", sql).decode().splitlines()
                require(result[0] == "ok" and int(result[1]) >= previous and
                        result[2] == row["state"]["Digest"], "live SQLite validation failed")
        dest_cpu, dest_peak = usage(current["Name"])
        report = dict(j, Interrupt=phase, Client=row, SourcePreMoveCPUus=cpu,
                      SourcePreMovePeakBytes=peak, OwnerCPUus=dest_cpu, OwnerPeakBytes=dest_peak)
        (args.out / (j["Tx"] + ".json")).write_text(json.dumps(report, indent=2))
        (args.out / "client.jsonl").write_bytes(logs)
        print(j["Phase"], phase or "ordinary", current["Node"], j["HoldMS"],
              j["RecoveryMS"], previous, flush=True)
    require(commits > 0, "no committed move")


if __name__ == "__main__":
    os.umask(0o077)
    main()
