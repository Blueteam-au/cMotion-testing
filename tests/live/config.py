"""Render identical workload definitions for two disposable guests."""
from budget import add_policy, migration
from wan_fixtures import CUTOVER_NAMES, ENTROPY, HUGE, HUGE_SQL, MODES

import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("node", choices=("a", "b"))
parser.add_argument("a")
parser.add_argument("b")
parser.add_argument("memory", type=int)
parser.add_argument("disk", type=int)
parser.add_argument("--sqlite", action="store_true", help="also create an SQLite test definition")
parser.add_argument("--sqlmap", action="store_true", help="SQLite with a separate anonymous mapping for stable RAM")
parser.add_argument("--sqlring", action="store_true", help="isolate both RAM regions and use a 256 KiB SQLite cache")
parser.add_argument("--sqlqueue", action="store_true", help="second split SQLite instance for ingress comparisons")
parser.add_argument("--bulkqueue", action="store_true", help="second bulk workload for queued ingress on 8086")
parser.add_argument("--bulk", action="store_true", help="also create a 2 GiB RAM, 4 GiB disk definition")
parser.add_argument("--subsecond-policy", action="store_true", help="use the original 35 ms transfer target with a subsecond limit")
parser.add_argument("--stage-stopped", action="store_true", help="verify a stopped Docker task before continuing it")
parser.add_argument("--baseline-disk-mibps", type=int, help="limit the first live disk payload in MiB/s")
parser.add_argument("--long-baseline", action="store_true", help="allow 550 s and 16 rounds for large live copies")
parser.add_argument("--transport-pairs", action="store_true", help="render matched WAN ledger and SQLite fixtures")
parser.add_argument("--freeze-trials", action="store_true", help="extend the WAN pairs with frozen-source trials")
parser.add_argument("--wan-pipeline", action="store_true", help="pipeline single-container transfers from A to B")
add_policy(parser, "balanced")
args = parser.parse_args()


def workload(script, port, size):
    return {
        "image": "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc",
        "command": ["python", "-B", "-c", Path(__file__).with_name(script).read_text(), str(args.memory)],
        "port": port, "healthPath": "/state", "matchBody": True, "memoryMiB": args.memory + 256,
        "volume": {"target": "/data", "sizeMiB": size}
    }


def bulk_ledger(port, huge=False):
    spec = workload("service.py", port, 4096)
    spec["command"][-1:] = ["2048", str(port), "1024"]
    if huge:
        spec["command"].append("huge")
    spec["memoryMiB"] = 2304
    return spec


workloads = {"demo": workload("service.py", 8080, args.disk)}
if args.sqlite:
    workloads["sqlite"] = workload("sqlite_service.py", 8081, max(args.disk, 1024))
if args.sqlmap:
    isolated = workload("sqlite_service.py", 8083, max(args.disk, 1024))
    isolated["command"].extend(["8083", "isolated"])
    workloads["sqlmap"] = isolated
for name, port in (("sqlring", 8084), ("sqlqueue", 8085)):
    if getattr(args, name):
        split = workload("sqlite_service.py", port, max(args.disk, 1024))
        split["command"].extend([str(port), "split"])
        workloads[name] = split
for name, port in (("bulk", 8082), ("bulkqueue", 8086)):
    if getattr(args, name):
        workloads[name] = bulk_ledger(port)

if args.freeze_trials and not args.transport_pairs:
    parser.error("--freeze-trials requires --transport-pairs")
if args.transport_pairs:
    if not args.wan_pipeline or len(workloads) != 1:
        parser.error("--transport-pairs needs --wan-pipeline and no other workloads")
    if args.disk < 512:
        parser.error("paired volumes need space for a 256 MiB payload and filesystem metadata")
    if args.memory < 2 or args.memory % 2:
        parser.error("the paired huge-page regions need a positive multiple of 2 MiB")
    workloads = {}
    for port, name in enumerate(CUTOVER_NAMES if args.freeze_trials else MODES, 8080):
        if name in ("bulk", "bulkqueue", "bulk3", *HUGE):
            spec = bulk_ledger(port, name in HUGE)
        elif name.startswith("db") or name in ENTROPY:
            spec = workload("sqlite_service.py", port, args.disk)
            layout = "entropy" if name in ENTROPY else "split"
            spec["command"].extend([str(port), "entropy-huge" if name in HUGE_SQL else layout])
        else:
            spec = workload("service.py", port, args.disk)
            spec["command"].extend([str(port), "256"])
        workloads[name] = spec

config = {
    "migration": migration(args),
    "node": args.node, "controller": "a",
    "nodes": {"a": {"address": args.a}, "b": {"address": args.b, "ssh": "c4-b"}},
    "hook": "/root/lab/handoff.py",
    "workloads": workloads,
}
if args.long_baseline:
    config["migration"].update(maxSeconds=550, maxRounds=16)
if args.transport_pairs:
    huge = dict.fromkeys(HUGE, 2048) | dict.fromkeys(HUGE_SQL, args.memory)
    config["migration"]["hugePageMiB"] = {k: v for k, v in huge.items() if k in workloads}
if args.wan_pipeline:
    if args.stage_stopped:
        parser.error("--wan-pipeline requires ordinary restore")
    config["migration"]["wanPipeline"] = True

if args.subsecond_policy:
    if args.target_delta_ms and args.target_delta_ms != 35:
        parser.error("--subsecond-policy already sets a 35 ms target")
    config["migration"].update(targetDeltaMs=35)
if args.stage_stopped:
    config.setdefault("migration", {})["stageStopped"] = True
if args.baseline_disk_mibps is not None:
    config.setdefault("migration", {})["baselineDiskMiBps"] = args.baseline_disk_mibps
print(json.dumps(config, indent=2))
