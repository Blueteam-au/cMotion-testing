"""Drive consecutive moves, recording client timings and checking ledger continuity."""
from budget import check_admission, pressure_refusal, readiness_refusal, timing_fields
from lab_ssh import admin_ssh
from wan_fixtures import ENTROPY, WAN_NAMES

import argparse
import gzip
import hashlib
import http.client
import ipaddress
import itertools
import json
import math
import subprocess
import sys
import time
from pathlib import Path


def snapshot(host, port=18080):
    conn = http.client.HTTPConnection(host, port, timeout=15)
    conn.request("GET", "/verify")
    r = conn.getresponse()
    if r.status != 200:
        raise RuntimeError(r.status)
    fields = r.read().decode().split()
    conn.close()
    return fields


def verify(d):
    if "failure" in d:
        raise ValueError(f"migration did not finish: {d['failure']}")
    if len(d["route"]) != 1 + len(d["moves"]) or (not d["moves"] and "refusal" not in d):
        raise ValueError("missing migration results")
    if "refusal" in d:
        job = d["refusal"]
        if (job["phase"] != "rolled-back" or job.get("downtime")
                or "drain" in job["durationMs"] or "stop" in job["durationMs"]):
            raise ValueError("expected to cancel before holding traffic")
        decision = job["rounds"][-1]["decision"] if job.get("rounds") else None
        if decision not in ("stalled", "timeout", "round-limit") and not pressure_refusal(job) and not readiness_refusal(job):
            raise ValueError("unexpected refusal reason")
    for move, (source, target) in zip(d["moves"], itertools.pairwise(d["route"])):
        if (move["from"]["node"], move["to"]["node"], move["phase"]) != (source, target, "committed"):
            raise ValueError("route disagrees with durable ownership")
        if "rounds" in move:
            if move["policy"].get("stageStopped") and "resume" not in move["durationMs"]:
                raise ValueError("missing stopped restore acknowledgement")
            if "profile" not in move["policy"]:
                check_admission(move)
    return client_summary(d, d["moves"])


def client_summary(d, jobs):
    """Check all requests and include the holds of the verified controller jobs."""
    verify_data(d)
    rows = d["rows"]
    writes = [r for r in rows if r[0] != "/ping"]
    summary = dict(writes=len(writes), pings=len(rows)-len(writes), errors=0,
                   fullLedgerVerified=not int(d["initial"][1]), maxLatency=max(r[2]-r[1] for r in rows))
    for name, stream in [("writes", writes), ("pings", [r for r in rows if r[0] == "/ping"])]:
        ordered = sorted(stream, key=lambda r: r[2])
        if len(ordered) < 2:
            raise ValueError(f"too few {name} samples")
        groups = [(host, list(group)) for host, group in itertools.groupby(ordered, key=lambda r: r[3])]
        if [host for host, _ in groups] != d["route"]:
            raise ValueError(f"unexpected backend order on {name}")
        summary[name+"MaxGap"] = max(y[2]-x[2] for x, y in itertools.pairwise(ordered))
        summary[name+"Cutovers"] = [b[1][0][2]-a[1][-1][2] for a, b in itertools.pairwise(groups)]
    summary["worstMs"] = 1000 * max(summary["writesMaxGap"], summary["pingsMaxGap"], summary["maxLatency"])
    totals = [timing_fields(job)["hold_to_activate_ms"] for job in jobs]
    summary["maxHoldToActivateMs"] = max((n for n in totals if n is not None), default=None)
    summary["worstTotalMs"] = max(summary["worstMs"], summary["maxHoldToActivateMs"] or 0)
    summary["under1s"] = summary["worstTotalMs"] < 1000
    summary["preferred500ms"] = summary["worstTotalMs"] <= 500
    summary["under5s"] = summary["worstMs"] < 5000  # For historical reports.
    return summary


def verify_data(d, ledger=None, *, acknowledged_only=False):
    """Replay acknowledgements and return the number of failed requests."""
    rows = d["rows"]
    initial = d["initial"]
    final = d["final"]
    failures = [r for r in rows if r[3] == "error"]
    if failures and not acknowledged_only:
        raise ValueError(f"{len(failures)} failures: {failures[:3]}")
    if any(not (0 <= row[1] <= row[2] and math.isfinite(row[2])) for row in rows):
        raise ValueError("invalid request timings")
    # Even rejected writes must appear once in the submission history.
    # Preserve the original paths for hashing. Any unacknowledged write
    # applied by the server will break the sequence or final ledger check.
    submitted = [r[0] for r in rows if r[0] != "/ping"]
    if set(submitted) != {f"/op/{i}" for i in range(len(submitted))}:
        raise ValueError("missing or duplicate write")
    if failures:
        if any(len(r) != 5 or not isinstance(r[4], str) for r in failures):
            raise ValueError("malformed request failure")
        rows = [r for r in rows if r[3] != "error"]
    if {r[4] for r in rows} != {initial[0]} or final[0] != initial[0]:
        raise ValueError("process restarted")
    if final[4] != initial[4] or final[6] != initial[6]:
        raise ValueError("random payload changed in RAM or on disk")
    writes = sorted((r for r in rows if r[0] != "/ping"), key=lambda r: r[5])
    ring = bytearray(8 * 2**20)
    if ledger is None and not int(initial[1]):
        ledger = hashlib.sha256()
    if ledger is not None and initial[7] != ledger.hexdigest():
        raise ValueError("initial ledger content differs")
    state = bytes.fromhex(initial[2])
    seq = int(initial[1])
    expected = {seq: state.hex()}
    for row in writes:
        seq += 1
        state = hashlib.sha256(state + row[0].encode()).digest()
        if row[5:] != [seq, state.hex(), seq * 4096]:
            raise ValueError(f"state or file position mismatch at {seq}")
        block = hashlib.shake_256(state).digest(65536) if d.get("workload") in ENTROPY else state * 2048
        if ledger is not None:
            ledger.update(block[:4096])
        expected[seq] = state.hex()
        offset = (seq % 128) * 65536
        ring[offset:offset + 65536] = block
    for row in rows:
        if row[0] == "/ping" and (expected.get(row[5]) != row[6] or row[7] != row[5]*4096):
            raise ValueError("persistent connection observed unknown process state")
    if final[1:4] != [str(seq), state.hex(), str(seq * 4096)]:
        raise ValueError("unexpected final state")
    if (not int(initial[1]) or len(writes) >= 128) and final[5] != hashlib.sha256(ring).hexdigest():
        raise ValueError("RAM ring differs")
    if ledger is not None and final[7] != ledger.hexdigest():
        raise ValueError("ledger content differs")
    return len(failures)


def audit(traces, *, acknowledged_only=False):
    """Verify a chronological history starting with an empty synthetic volume."""
    ledger = hashlib.sha256()
    previous = None
    count = failures = request_errors = 0
    for d in traces:
        before = d["initial"]
        if previous is None:
            if int(before[1]) != 0:
                raise ValueError("history must start with an empty ledger")
        else:
            last = previous["final"]
            if (d["workload"] != previous["workload"] or before[1] != last[1]
                    or before[3] != last[3] or before[6:] != last[6:]):
                raise ValueError("different workload or missing persistent history")
            if before[0] == last[0] and before != last:
                raise ValueError("unexplained RAM state change")
        errors = verify_data(d, ledger, acknowledged_only=acknowledged_only)
        request_errors += errors
        previous = d
        count += 1
        failures += int("failure" in d or errors > 0)
    if previous is None:
        raise ValueError("empty history")
    return dict(traces=count, failedRuns=failures, requestErrors=request_errors, records=int(previous["final"][1]),
                ledger=ledger.hexdigest())


def run(path, count, rate, workload, ssh_config, target_delta_ms, expect_refusal, client_node="b", sudo=False):
    if path.exists():
        raise FileExistsError(path)
    if count < 1 or rate < 1:
        raise ValueError("expected positive move count and write rate")
    # For remote runs the workstation uses its own lab credentials. Neither
    # host needs a general login key to its peer.
    controller = admin_ssh(ssh_config, "a", sudo)
    client_host = admin_ssh(ssh_config, client_node, sudo)
    cfg = json.loads(subprocess.check_output([*controller, "cat", "/etc/c4-migrate/config.json"]))
    if cfg["hook"] != "/root/lab/handoff.py" or cfg["node"] != "a":
        raise ValueError("expected lab controller configuration")
    host = str(ipaddress.IPv4Address(cfg["nodes"]["a"]["address"]))
    port = int(cfg["workloads"][workload]["port"]) + 10000
    if not 1 <= port <= 65535:
        raise ValueError("invalid test port")

    def snap():
        if client_host:
            return subprocess.check_output([
                *client_host, "curl", "--fail", "--silent", "--max-time", "20",
                f"http://{host}:{port}/verify",
            ], text=True).split()
        return snapshot(host, port)

    def status():
        return json.loads(subprocess.check_output([*controller, "cmotion", "status"]))

    before = status()
    source = before["owners"][workload]["node"]
    d = dict(rate=rate, initial=snap(), route=[source], moves=[], workload=workload,
             client=client_node if client_host else "a")
    cmd = [*client_host, "python3", "/root/lab/client.py", host, str(rate), str(port)]
    options = ["--target-delta-ms", str(target_delta_ms)] if target_delta_ms else []
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as client:
        if client.stdout.readline().strip() != "ready":
            raise RuntimeError("client did not start")
        try:
            for i in range(count):
                target = "b" if d["route"][-1] == "a" else "a"
                result = subprocess.check_output([*controller, "cmotion", *options, "move", workload, target])
                job = json.loads(result)["last"]
                d["moves"].append(job)
                d["route"].append(target)
                print(f"{i+1} -> {target}", job["durationMs"], job["bytes"], flush=True)
                time.sleep(1)
        except subprocess.CalledProcessError as exc:
            after = status()
            if (expect_refusal and not d["moves"] and not after.get("active")
                    and after["last"]["id"] != before["last"]["id"]
                    and before["owners"] == after["owners"]):
                d["refusal"] = after["last"]
            else:
                d["failure"] = f"controller exited {exc.returncode}"
        finally:
            d["rows"] = json.loads(client.communicate(input="stop\n", timeout=45)[0])
    # Retain evidence even when automatic rollback or a failed final probe
    # makes the run ineligible as a successful benchmark.
    try:
        if "failure" not in d or not status().get("active"):
            d["final"] = snap()
    except (subprocess.CalledProcessError, OSError, http.client.HTTPException) as exc:
        d.setdefault("failure", f"final snapshot failed: {exc}")
    if expect_refusal and "refusal" not in d:
        d.setdefault("failure", "expected refusal")
    with gzip.open(path, "xt") as f:
        json.dump(d, f)
    return d


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("moves", nargs="?", type=int)
    parser.add_argument("rate", nargs="?", type=int)
    parser.add_argument("--workload", choices=WAN_NAMES, default="demo")
    parser.add_argument("--ssh-config", type=Path, help="workstation config with a and b aliases")
    parser.add_argument("--sudo", action="store_true", help="use sudo -n on both SSH guests")
    parser.add_argument("--client-node", choices=("a", "b"), default="b",
                        help="SSH lab host running the client (use a for a source-local WAN test)")
    parser.add_argument("--target-delta-ms", type=int)
    parser.add_argument("--budget-ms", type=int, default=1000,
                        help="fail if any request latency or completion gap reaches this limit")
    parser.add_argument("--expect-refusal", action="store_true")
    args = parser.parse_args()
    if args.sudo and not args.ssh_config:
        parser.error("--sudo requires --ssh-config")
    if args.budget_ms <= 0:
        parser.error("provide a positive client budget")
    if args.moves is None:
        with gzip.open(args.file, "rt") as f:
            trace = json.load(f)
    elif not args.rate:
        parser.error("provide a write rate")
    else:
        trace = run(args.file, args.moves, args.rate, args.workload, args.ssh_config,
                    args.target_delta_ms, args.expect_refusal, args.client_node, args.sudo)
    summary = verify(trace)
    print(json.dumps(summary, indent=2))
    if summary["worstTotalMs"] >= args.budget_ms:
        sys.exit(f"missed {args.budget_ms} ms interruption target")
