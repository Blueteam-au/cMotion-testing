import json
import sys
from pathlib import Path

node, a, b, memory, disk = sys.argv[1:]
print(json.dumps({
    "node": node, "controller": "a",
    "nodes": {"a": {"address": a}, "b": {"address": b, "ssh": "c4-b"}},
    "hook": "/root/lab/handoff.py",
    "workloads": {"demo": {
        "image": "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc",
        "command": ["python", "-B", "-c", Path(__file__).with_name("service.py").read_text(), memory],
        "port": 8080, "healthPath": "/state", "matchBody": True, "memoryMiB": int(memory)+256,
        "volume": {"target": "/data", "sizeMiB": int(disk)}
    }}
}, indent=2))
