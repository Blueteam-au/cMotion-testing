#!/usr/bin/env python3
"""Development adapter. HAProxy stays outside the migration worker."""
import json
import socket
import sys
import time
from pathlib import Path


def admin(command):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(1)
        s.connect(sock)
        s.sendall((command + "\n").encode())
        s.shutdown(socket.SHUT_WR)
        return s.makefile().read()


msg = json.load(sys.stdin)
if msg["version"] != 1 or msg["workload"] not in ("demo", "sqlite", "bulk", "pocket", "atlas", "atlas2", "churn", "huge", "churn2"):
    sys.exit("unexpected test workload")
sock = "/run/c4-lab.sock" if msg["workload"] == "demo" else "/run/c4-lab-" + msg["workload"] + ".sock"
if msg["event"] not in ("hold", "activate") or msg["node"] not in ("a", "b"):
    sys.exit("unexpected route")
node = msg["node"]
route = "hold" if msg["event"] == "hold" else node
reply = admin(f"experimental-mode on;set var proc.route str({route});get var proc.route")
if f"value=<{route}>" not in reply:
    sys.exit("failed to switch proxy")
if route == "hold":
    time.sleep(0.02)
    for _ in range(100):
        row = next(x for x in admin("show stat").splitlines() if x.startswith(node + ",BACKEND,"))
        if int(row.split(",")[4]) == 0:
            break
        time.sleep(0.01)
    else:
        sys.exit("failed to drain")
# Only the lab uses fault injection. Never enable this adapter on a live ingress.
trigger = Path("/run/c4-lab-drop-" + msg["event"])
if trigger.exists():
    trigger.unlink()
    sys.exit("simulated lost acknowledgement")
print(json.dumps({key: msg[key] for key in ("id", "version", "event", "node")} | {"ok": True}))
