"""Send one resumable OCI blob upload through a live round trip on the lab pair."""
import argparse
import hashlib
import http.client
import itertools
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
from time import monotonic_ns, sleep
from urllib.parse import urlsplit

from budget import hold_to_activate
from lab_ssh import admin_ssh

BLOBS = "/v2/cmotion/blobs/"
CHUNK = 128 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def upload_path(location):
    # Use only the path and query. Every request must go to the original gate.
    parsed = urlsplit(location)
    require(parsed.path.startswith(BLOBS + "uploads/") and not parsed.fragment, "invalid upload location")
    return parsed.path + ("?" + parsed.query if parsed.query else "")


def upload(connection, finished):
    rows = []
    connection.connect()
    sock = connection.sock
    start = monotonic_ns()

    def send(method, path, status, payload=None, headers=None):
        began = monotonic_ns() - start
        require(connection.sock is sock, "lost the downstream connection")
        connection.request(method, path, body=payload, headers=headers or {})
        with connection.getresponse() as response:
            require(response.status == status, f"{method} returned HTTP {response.status}")
            if method == "GET":
                actual = hashlib.file_digest(response, "sha256").hexdigest()
                require(actual == digest.hexdigest(), "blob readback mismatch")
            else:
                response.read()
            rows.append([method, began, monotonic_ns() - start, response.getheader("X-Backend")])
            return response.headers

    headers = send("POST", BLOBS + "uploads/", 202)
    digest = hashlib.sha256()
    offset = 0
    while not finished():
        require(offset < 512 * 1024**2, "upload reached the lab size limit")
        block = os.urandom(CHUNK)
        end = offset + CHUNK
        headers = send("PATCH", upload_path(headers["Location"]), 202, block,
                       {"Content-Type": "application/octet-stream", "Content-Range": f"{offset}-{end - 1}"})
        require(headers.get("Range") == f"0-{end - 1}", "registry acknowledged the wrong byte range")
        digest.update(block)
        offset = end
        if offset == 12 * CHUNK:
            print("ready", flush=True)
        sleep(.025)
    path = upload_path(headers["Location"])
    ref = "sha256:" + digest.hexdigest()
    sent = send("PUT", path + ("&" if "?" in path else "?") + "digest=" + ref, 201, b"",
                {"Content-Type": "application/octet-stream"})
    require(sent.get("Docker-Content-Digest") == ref, "wrong committed digest")
    send("GET", BLOBS + ref, 200)
    return {"bytes": offset, "digest": ref, "rows": rows}


def verify(trace):
    rows = trace["rows"]
    chunks = len(rows) - 3
    require(chunks >= 12 and trace["bytes"] == chunks * CHUNK, "wrong byte count")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", trace.get("digest", "")), "missing or malformed blob digest")
    require([r[0] for r in rows] == ["POST"] + ["PATCH"] * chunks + ["PUT", "GET"], "incomplete upload")
    jobs = trace["moves"]
    rollback = trace.get("rollback")
    require(len(jobs) < 2 if rollback else len(jobs) == 2, "incomplete round trip")
    route = ["a", "b", "a"][:len(jobs) + 1]
    require(rows[0][3] == "a" and rows[-1][3] == rows[-2][3] == route[-1]
            and [n for n, _ in itertools.groupby(r[3] for r in rows[1:-2])] == route,
            "expected chunks on every confirmed owner")
    receipts = jobs + ([rollback] if rollback else [])
    require(all(x["to"] == y["from"] for x, y in itertools.pairwise(receipts)), "inconsistent ownership")
    for job, (src, dst) in zip(jobs, itertools.pairwise(route)):
        require(job["workload"] == "registry" and job["phase"] == "committed"
                and job["from"]["node"] == src and job["to"]["node"] == dst, "wrong registry receipt")
    if rollback:
        require(rollback["phase"] == "rolled-back" and rollback["workload"] == "registry"
                and rollback["from"]["node"] == route[-1]
                and rollback["to"]["node"] == ("b" if route[-1] == "a" else "a"),
                "wrong registry rollback")
    require(all(0 <= r[1] < r[2] for r in rows)
            and all(x[2] <= y[1] for x, y in itertools.pairwise(rows)), "invalid client timings")
    gaps = [(y[2] - x[2]) / 1e6 for x, y in itertools.pairwise(rows)]
    holds = [hold_to_activate(job) for job in receipts if job["phase"] == "committed" or job.get("downtime")]
    return dict(bytes=trace["bytes"], chunks=chunks, maxGapMs=max(gaps), rolledBack=bool(rollback),
                maxRequestMs=max((r[2] - r[1]) / 1e6 for r in rows),
                cutoverMs=[gap for gap, (x, y) in zip(gaps, itertools.pairwise(rows)) if x[3] != y[3]],
                maxHoldMs=max(holds, default=None))


def drive(config, sudo, output):
    controller = admin_ssh(config, "a", sudo)
    client = admin_ssh(config, "b", sudo)
    state = json.loads(subprocess.check_output([*controller, "cmotion", "status"]))
    owner = state["owners"]["registry"]
    require(not state.get("active") and owner["node"] == "a", "start on A with an idle controller")
    moves = []
    rollback = None
    with output.open("x") as evidence, subprocess.Popen(
            [*client, "python3", "-B", "/root/lab/registry_check.py", "--client"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as writer:
        require(writer.stdout.readline().strip() == "ready", "registry client failed to warm up")
        try:
            for target in ("b", "a"):
                previous = (state.get("last") or {}).get("id")
                result = subprocess.run([*controller, "cmotion", "move", "registry", target], stdout=subprocess.PIPE)
                if result.returncode:
                    # Let the uploader finish and verify the blob on the retained owner.
                    state = json.loads(subprocess.check_output([*controller, "cmotion", "status"]))
                    job = state.get("last") or {}
                    require(not state.get("active") and job.get("id") != previous
                            and job.get("phase") == "rolled-back" and job.get("workload") == "registry"
                            and job["from"] == owner == state["owners"]["registry"]
                            and job["to"]["node"] == target, "move failed without a confirmed rollback")
                    rollback = job
                    break
                state = json.loads(result.stdout)
                job = state["last"]
                require(not state.get("active") and job["from"] == owner and state["owners"]["registry"] == job["to"],
                        "unexpected registry generation")
                moves.append(job)
                owner = job["to"]
                sleep(1)
        finally:
            writer.stdin.close()
            result = writer.stdout.read()
            require(writer.wait() == 0, "upload failed")
            trace = json.loads(result) | {"moves": moves}
            if rollback:
                trace["rollback"] = rollback
            json.dump(trace, evidence)
    return verify(trace)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("lab.conf"))
    parser.add_argument("--sudo", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--client", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.client:
        settings = json.loads(Path("/etc/c4-migrate/config.json").read_text())
        require(settings["node"] == "b" and settings["hook"] == "/root/lab/handoff.py"
                and settings["workloads"]["registry"]["port"] == 5000, "disposable registry lab only")
        conn = http.client.HTTPConnection(settings["nodes"]["a"]["address"], 15000, timeout=20)
        try:
            print(json.dumps(upload(conn, lambda: select.select([sys.stdin], [], [], 0)[0])))
        finally:
            conn.close()
    else:
        report = verify(json.loads(args.replay.read_text())) if args.replay else drive(args.config, args.sudo, args.output)
        print(json.dumps(report, indent=2))
        if report["rolledBack"]:
            sys.exit("upload verified, migration rolled back")
        if max(report[key] for key in ("maxHoldMs", "maxGapMs", "maxRequestMs")) >= 1000:
            sys.exit("missed 1000 ms interruption target")
