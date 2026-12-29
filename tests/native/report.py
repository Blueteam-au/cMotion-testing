#!/usr/bin/env python3
"""Join durable receipts to client logs. Emit no route keys or IP addresses."""
import csv
import json
from pathlib import Path
import sys

from trial import read_json, require, verify_state


def rows(root):
    receipts = sorted((read_json(f) for f in (root / "journal").glob("*.json")
                       if f.name != "native.json"), key=lambda j: j["Started"])
    require(receipts[0]["Phase"] == "Owned", "missing seed")
    first = receipts[0]["State"]
    current = receipts[0]["Source"]
    gateway = receipts[0]["Gateway"]
    f = next(p for p in (root / "final-client.jsonl", root / "client.jsonl",
                         root / "results/client.jsonl") if p.exists())
    logs = [json.loads(line) for line in f.read_text().splitlines()]
    owners = []
    observed = {}
    previous = -1
    for row in logs:
        state = row["state"]
        verify_state(state, first)
        require(row["requests"] > previous and row["requests"] // 2 == state["Count"],
                "wrong client sequence")
        previous = row["requests"]
        if not owners or owners[-1] != row["owner"]:
            owners.append(row["owner"])
            observed[row["owner"]] = row
    expected = [current["UID"]]
    for j in receipts[1:]:
        require(j["Gateway"] == gateway and j["Source"] == current, "ownership chain broken")
        verify_state(j["State"], first)
        rounds = j["Rounds"] or []
        committed = j["Phase"] == "Committed"
        require(committed or j["Phase"] == "RolledBack", "unfinished transaction")
        switch = {}
        if committed:
            require(rounds[-1]["decision"] == "cutover", "missing convergence decision")
            require(j["Target"]["Node"] != current["Node"] and
                    j["Target"]["UID"] != current["UID"], "no relocation")
            current = j["Target"]
            expected.append(current["UID"])
            switch = observed[current["UID"]]
            require(switch["state"]["Count"] in (j["State"]["Count"], j["State"]["Count"]+1),
                    "client count does not span cutover")
        yield dict(lab=root.name, transaction=j["Tx"], started=j["Started"],
                   source=j["Source"]["Node"], source_uid=j["Source"]["UID"],
                   target=j["Target"]["Node"], target_uid=j["Target"]["UID"],
                   process_id=first["ID"], count=j["State"]["Count"],
                   offset=j["State"]["Offset"], checksum=j["State"]["Digest"],
                   phase=j["Phase"], passes=len(rounds),
                   decision=rounds[-1]["decision"] if rounds else "",
                   estimate_ms=rounds[-1]["estimatedPauseMs"] if rounds else "",
                   total_ms=j["DurationMS"], hold_ms=j["HoldMS"] if j["HoldMS"] > 0 else "",
                   switch_gap_us=switch.get("gapUs", ""), recovery_ms=j["RecoveryMS"] or "",
                   dump_ms=j["DumpMS"] or "", restore_ms=j["RestoreMS"] or "",
                   readiness_ms=j["ReadinessMS"] or "",
                   live_memory_bytes=sum(r["memoryBytes"] for r in rounds),
                   final_memory_bytes=j["FinalBytes"], live_disk_bytes=sum(r["diskBytes"] for r in rounds),
                   final_disk_bytes=j["FinalDiskBytes"], sqlite_bytes=j.get("DatabaseBytes", 0),
                   disk_sha256=j["DiskDigest"], sqlite_sha256=j.get("DatabaseDigest", ""))
    require(owners == expected, "observed route order differs from receipts")
    print(root.name, "requests", previous, "max gap us", logs[-1]["maxGapUs"],
          "max latency us", logs[-1]["maxLatencyUs"], file=sys.stderr)


def main():
    writer = None
    for root in sys.argv[1:]:
        for row in rows(Path(root)):
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)


if __name__ == "__main__":
    main()
