"""Render identical workload definitions for two disposable guests."""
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

print(json.dumps({
    "node": args.node, "controller": "a",
    "nodes": {"a": {"address": args.a}, "b": {"address": args.b, "ssh": "c4-b"}},
    "hook": "/root/lab/handoff.py",
    "workloads": workloads,
}, indent=2))
