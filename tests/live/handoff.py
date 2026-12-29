#!/usr/bin/env python3
"""Disposable lab adapter. HAProxy stays outside the migration worker."""
import fcntl
import json
import re
import socket
import sys
import time

from wan_fixtures import WAN_NAMES


def admin(path, command):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(1)
        s.connect(path)
        s.sendall((command + "\n").encode())
        s.shutdown(socket.SHUT_WR)
        return s.makefile().read()


def lease(msg, current, now):
    """Round numbers order replacements within a job. Retries never extend TTL."""
    job = msg["id"]
    step = msg.get("round")
    if "round" in msg and (type(step) is not int or not 1 <= step < 16):
        raise ValueError("invalid lease round")
    prior = re.fullmatch(r"([a-f0-9]{32})_(\d+)_(\d+)(?:_(\d+))?", current)
    if not prior and current != "off":
        raise ValueError("unknown lease state")
    if prior and prior[1] != job and int(prior[2]) > now:
        raise ValueError("different pacing lease")
    same = prior and prior[1] == job
    if same and (step is None) != (prior[4] is None):
        raise ValueError("lease mode changed")
    if same and step and step < int(prior[4]):
        raise ValueError("stale lease round")
    if msg["event"] == "unpace":
        # A lost replacement may leave the previous round installed. Clear
        # either one and remember the sequence to reject a late retry.
        return f"{job}_0_0_{step}" if step else "off"
    delay, ttl = msg["delayMs"], msg["leaseMs"]
    if not (type(delay) is int and type(ttl) is int and 1 <= delay <= 250 and max(100, delay) <= ttl <= 30000):
        raise ValueError("invalid pacing policy")
    if same and (not step or step == int(prior[4])):
        if delay != int(prior[3]):
            raise ValueError("replayed lease with different delay")
        return current
    suffix = f"_{step}" if step else ""
    return f"{job}_{now + ttl}_{delay}{suffix}"


def health(msg):
    import http.client
    start = time.monotonic_ns()
    conn = http.client.HTTPConnection(msg["address"], msg["port"], timeout=0.5)
    try:
        conn.request("GET", msg["healthPath"])
        response = conn.getresponse()
        healthy = response.status == 200 and len(response.read(16385)) <= 16384
    except (OSError, http.client.HTTPException):
        healthy = False
    finally:
        conn.close()
    return healthy, (time.monotonic_ns() - start + 999999) // 1000000


def observe(msg, stats):
    import csv
    try:
        rows = csv.DictReader(stats.lstrip("# ").splitlines())
        row, = (r for r in rows if r["pxname"] == msg["node"] and r["svname"] == "BACKEND")
        busy, queued, latency = (int(row[key]) for key in ("scur", "qcur", "ttime"))
        if min(busy, queued, latency) < 0:
            raise ValueError("invalid counters")
        up = row["status"] == "UP"
    except (ValueError, KeyError, TypeError, csv.Error) as exc:
        raise ValueError("missing or invalid HAProxy backend statistics") from exc
    if "maxInFlight" in msg and busy + queued > msg["maxInFlight"]:
        # No need to add a probe to an already overloaded backend.
        return dict(healthy=False, latencyMs=latency, inFlight=busy + queued)
    healthy, probe = health(msg)
    return dict(healthy=up and healthy, latencyMs=max(latency, probe), inFlight=busy + queued)


def handle(msg, command):
    event, node = msg["event"], msg["node"]
    ack = {key: msg[key] for key in ("id", "version", "event", "node")} | {"ok": True}
    if event in ("pace", "unpace", "observe"):
        if node != msg["source"] or not re.fullmatch("[a-f0-9]{32}", msg["id"]):
            raise ValueError("unexpected feedback or pacing request")
        if event != "unpace" and f"value=<{node}>" not in command("experimental-mode on;get var proc.route"):
            raise ValueError("expected a live source route")
        if event == "observe":
            return ack | observe(msg, command("show stat"))
        current = re.search(r"value=<([^>]*)>", command("experimental-mode on;get var proc.pace"))
        if not current:
            raise ValueError("missing pacing variable")
        value = lease(msg, current[1], time.time_ns() // 1000000)
        reply = command(f"experimental-mode on;set var proc.pace str({value});get var proc.pace")
        if f"value=<{value}>" not in reply:
            raise ValueError("failed to change pacing")
        if "round" in msg:
            ack["round"] = msg["round"]
            if event == "pace":
                ack["delayMs"] = msg["delayMs"]
        return ack
    route = "hold" if event == "hold" else node
    reply = command(f"experimental-mode on;set var proc.route str({route});get var proc.route")
    if f"value=<{route}>" not in reply:
        raise ValueError("failed to switch proxy")
    if route == "hold":
        time.sleep(0.02)
        for _ in range(100):
            row = next(x for x in command("show stat").splitlines() if x.startswith(node + ",BACKEND,"))
            if int(row.split(",")[4]) == 0 and int(row.split(",")[2]) == 0:
                break
            time.sleep(0.01)
        else:
            raise ValueError("failed to drain")
    # Only the lab uses fault injection. Never enable this adapter on a live ingress.
    from pathlib import Path
    trigger = Path("/run/c4-lab-drop-" + event)
    if trigger.exists():
        witness = trigger.read_text() == "observe-" + msg["workload"]
        trigger.unlink()
        if witness:
            from stack_stage import observe_writes
            proof = observe_writes(msg["workload"], node, rollback=False)
            if proof["id"] != msg["id"]:
                raise ValueError("wrong activation witness")
            with trigger.with_suffix(".proof").open("x") as f:
                json.dump(proof, f)
        sys.exit("simulated lost acknowledgement")
    return ack


def main():
    msg = json.load(sys.stdin)
    if msg["version"] != 1 or msg["workload"] not in (*WAN_NAMES, "registry", "pocket", "atlas", "atlas2", "churn", "huge", "churn2"):
        sys.exit("unexpected test workload")
    sock = "/run/c4-lab.sock" if msg["workload"] == "demo" else "/run/c4-lab-" + msg["workload"] + ".sock"
    if msg["event"] not in ("hold", "activate", "pace", "unpace", "observe") or msg["node"] not in ("a", "b"):
        sys.exit("unexpected route")
    with open(sock + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print(json.dumps(handle(msg, lambda command: admin(sock, command))))


if __name__ == "__main__":
    main()
