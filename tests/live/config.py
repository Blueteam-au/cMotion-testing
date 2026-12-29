"""Render identical workload definitions for two disposable guests."""
from budget import add_policy, migration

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
parser.add_argument("--bulk", action="store_true", help="also create a 2 GiB RAM, 4 GiB disk definition")
parser.add_argument("--subsecond-policy", action="store_true", help="use the original 35 ms transfer target with a subsecond limit")
parser.add_argument("--stage-stopped", action="store_true", help="verify a stopped Docker task before continuing it")
parser.add_argument("--baseline-disk-mibps", type=int, help="limit the first live disk payload in MiB/s")
add_policy(parser, "balanced")
args = parser.parse_args()


def workload(script, port, size):
    return {
        "image": "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc",
        "command": ["python", "-B", "-c", Path(__file__).with_name(script).read_text(), str(args.memory)],
        "port": port, "healthPath": "/state", "matchBody": True, "memoryMiB": args.memory + 256,
        "volume": {"target": "/data", "sizeMiB": size}
    }


workloads = {"demo": workload("service.py", 8080, args.disk)}
if args.sqlite:
    workloads["sqlite"] = workload("sqlite_service.py", 8081, max(args.disk, 1024))
if args.bulk:
    bulk = workload("service.py", 8082, 4096)
    bulk["command"][-1:] = ["2048", "8082", "1024"]
    bulk["memoryMiB"] = 2304
    workloads["bulk"] = bulk

config = {
    "migration": migration(args),
    "node": args.node, "controller": "a",
    "nodes": {"a": {"address": args.a}, "b": {"address": args.b, "ssh": "c4-b"}},
    "hook": "/root/lab/handoff.py",
    "workloads": workloads,
}
if args.subsecond_policy:
    if args.target_delta_ms and args.target_delta_ms != 35:
        parser.error("--subsecond-policy already sets a 35 ms target")
    config["migration"].update(targetDeltaMs=35)
if args.stage_stopped:
    config.setdefault("migration", {})["stageStopped"] = True
if args.baseline_disk_mibps is not None:
    config.setdefault("migration", {})["baselineDiskMiBps"] = args.baseline_disk_mibps
print(json.dumps(config, indent=2))
