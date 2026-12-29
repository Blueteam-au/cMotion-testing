"""Run one paired WAN lab observation from the operator workstation."""
import argparse
import gzip
import json
import secrets
import subprocess
import time
from datetime import datetime
from pathlib import Path

from check import audit, client_summary, verify, verify_data
from wan_fixtures import CUTOVER_NAMES, MODES, private_peers


def performance(job, setup_s):
    baseline = job["rounds"][0]
    if baseline["decision"] != "baseline" or baseline["transferMs"] <= 0:
        raise ValueError("missing baseline transfer")
    size = baseline["diskBytes"] + baseline["memoryBytes"]
    start, end = (datetime.fromisoformat(job[key].replace("Z", "+00:00"))
                  for key in ("started", "ended"))
    duration = (end - start).total_seconds()
    # SSH connects inside the job. The one-use TCP receiver starts earlier.
    return dict(baseline_MBps=size / baseline["transferMs"] / 1000,
                job_s=duration, job_with_setup_s=duration + setup_s)


def check_move(data, status, name):
    if data["workload"] != name or data["route"] != ["a", "b"] or data["client"] != "a":
        raise ValueError("wrong workload, client or migration direction")
    job, = data["moves"]
    if status.get("active") or status["last"] != job or status["owners"][name] != job["to"]:
        raise ValueError("trace disagrees with final controller state")
    summary = verify(data)
    if not summary["fullLedgerVerified"]:
        raise ValueError("paired runs need a fresh, empty ledger")
    return summary


def confirm_cutover(job, log, cutover, *, rollback=False):
    stop = job["sourceStop"][job["workload"]]
    pin = stop.get("lab")
    if cutover == "exit":
        if (rollback or pin or "lab pinned" in log
                or not 0 < stop["dumpMs"] <= stop["dockerMs"] <= stop["unmountMs"]):
            raise ValueError("missing ordinary source exit and unmount")
        return
    if (cutover not in ("freeze", "overlap") or not pin or stop.get("exitMs") is not None
            or stop.get("dockerMs") or stop.get("unmountMs")
            or pin["PID"] <= 1 or bool(pin.get("Parallel")) != (cutover == "overlap")
            or not 0 < stop["dumpMs"] <= pin["StoppedMs"] <= pin["GroupMs"]
            or not 0 < pin["FilesystemMs"]
            or (pin["GroupMs"] > pin["FilesystemMs"] if cutover == "freeze"
                else pin["GroupMs"] < pin["FilesystemMs"])):
        raise ValueError("missing frozen-source evidence")
    identity = f'{job["id"]} pid={pin["PID"]}'
    if rollback:
        if '"phase":"committing"' in log or "lab retired" in log:
            raise ValueError("rollback crossed the commit point")
        events = (f"lab resumed {identity}\n", '"phase":"reverting"',
                  "lab injected rollback after target probe; rolled back to a")
    else:
        if "lab resumed" in log:
            raise ValueError("source resumed on a committed move")
        events = ('"phase":"committing"', '"phase":"cleaning"', f"lab retired {identity} after activation")
    position = 0
    for event in (f"lab pinned {identity} ", '"phase":"restoring"',
                  f'lab frozen after destination health check {job["id"]}\n', *events):
        position = log.index(event, position) + len(event)


def check_rollback(data, before, after, name, log, cutover, original, resumed, *, reuse=False, history=()):
    """Validate an injected failure separately from committed-move benchmarks."""
    job = after["last"]
    if (data.get("failure") != "controller exited 1" or data["moves"] or data["client"] != "a"
            or data["workload"] != name or data["route"] != ["a"] or after.get("active")
            or job["id"] == before["last"]["id"] or job["phase"] != "rolled-back"
            or job["workload"] != name or job["from"] != before["owners"][name]
            or job["from"]["node"] != "a" or job["to"]["node"] != "b"
            or after["owners"] != before["owners"]):
        raise ValueError("missing automatic rollback to the original owner")
    confirm_cutover(job, log, cutover, rollback=True)
    if reuse != (f'lab rollback on existing workers {job["id"]}\n' in log):
        raise ValueError("unexpected recovery connection")
    if original != resumed or int(original.split()[1]) != job["sourceStop"][name]["lab"]["PID"]:
        raise ValueError("original process did not resume")
    summary = client_summary(data, [job])
    if history:
        traces = [*history, data]
        if any(a["final"] != b["initial"] for a, b in zip(traces, traces[1:])):
            raise ValueError("changed source between rollback attempts")
        summary["records"] = audit(traces)["records"]
        summary["fullLedgerVerified"] = True
    if not summary["fullLedgerVerified"]:
        raise ValueError("rollback tests need a fresh ledger or the complete prior history")
    return dict(summary, cutover=cutover, rolledBack=True, reusedWorkers=reuse, requestErrors=0)


def check_link(cfg, peer, call):
    if peer.get("node") != "b" or peer["nodes"] != cfg["nodes"]:
        raise ValueError("peer addresses disagree")
    a, b = private_peers(cfg)
    for node, src, dst in (("a", a, b), ("b", b, a)):
        route, = json.loads(call(node, f"ip -j route get {dst}"))
        if route.get("dev") != "wg0" or route.get("prefsrc") != str(src):
            raise ValueError("expected both peers to use their private wg0 addresses")


def run(config, folder, name, label, rate, cutover=None, abort=None, *, reuse=False, history=()):
    # Use the same transport for every timed source retirement trial.
    if abort and cutover not in ("freeze", "overlap"):
        raise ValueError("a rollback test requires a frozen source")
    if reuse and abort != "direct":
        raise ValueError("worker reuse requires a direct rollback test")
    if history and not abort:
        raise ValueError("only rollback trials can continue a previous ledger")
    if not cutover and name not in MODES:
        raise ValueError("extra workloads require an explicit cutover mode")
    mode = abort or ("direct" if cutover else MODES[name])
    prefix = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-F", str(config)]
    trace = folder / (label + ".json.gz")
    if not label.isascii() or not label.isalnum() or rate < 1 or trace.exists():
        raise ValueError("use a fresh alphanumeric label and a positive rate")

    def call(node, command, data=b""):
        return subprocess.check_output([*prefix, node, command], input=data)

    cfg = json.loads(call("a", "cat /etc/c4-migrate/config.json"))
    if (cfg["node"] != "a" or cfg["controller"] != "a" or not cfg["migration"].get("wanPipeline")
            or cfg["hook"] != "/root/lab/handoff.py" or "ledger2" not in cfg["workloads"]):
        raise ValueError("expected the transport lab")
    check_link(cfg, json.loads(call("b", "cat /etc/c4-migrate/config.json")), call)
    if cutover and any(call(n, "c4-migrate lab-cutover-version").strip()
                       != b"frozen-source-v1" for n in "ab"):
        raise ValueError("both guests need the frozen-source lab build")
    before = json.loads(call("a", "c4-migrate status"))
    if before.get("active") or before["owners"][name]["node"] != "a":
        raise ValueError("expected an idle controller and a workload on A")
    if abort:
        inspect = "docker inspect -f '{{.Id}} {{.State.Pid}} {{.State.StartedAt}}' c4m-app-" + name
        original = call("a", inspect)
        (folder / (label + "-before.pid")).write_bytes(original)
        (folder / (label + "-before.json")).write_text(json.dumps(before))
    port = 10000 + int(cfg["workloads"][name]["port"])
    warm = call("a", f"curl -fsS --max-time 10 -o /dev/null -w '%{{http_code}} %{{time_total}}' http://127.0.0.1:{port}/_warm")
    if not warm.startswith(b"204 "):
        raise RuntimeError("tunnel warmup failed")
    start = time.monotonic()
    receiver = None
    try:
        env = ""
        if mode == "direct":
            ticket = secrets.token_bytes(32)
            receiver = subprocess.Popen([*prefix, "b", "python3 -B /root/lab/direct_once.py"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            receiver.stdin.write(ticket)
            receiver.stdin.close()
            if receiver.stdout.readline() != b"ready\n":
                raise RuntimeError("direct receiver did not bind")
            call("a", "umask 077; set -C; cat > /run/c4-lab-once", ticket)
            env = "C4_LAB_DIRECT=1 "
        if cutover in ("freeze", "overlap"):
            env += "C4_LAB_FREEZE=1 "
        if cutover == "overlap":
            env += "C4_LAB_OVERLAP=1 "
        if abort:
            env += "C4_LAB_ABORT=1 "
        if reuse:
            env += "C4_LAB_REUSE=1 "
        setup = time.monotonic() - start if receiver else 0.0
        print(name, mode, "setup", round(setup, 3), "s", flush=True)
        command = (f"cd /root/lab && test ! -e {label}.json.gz || exit 2; "
                   f"{env}python3 -B check.py {label}.json.gz 1 {rate} --workload {name} >{label}.log 2>&1; "
                   f"echo $?; c4-migrate status >{label}-status.json")
        result = call("a", command).strip()
        elapsed = time.monotonic() - start
        for suffix in (".log", "-status.json", ".json.gz"):
            path = label + suffix
            (folder / path).write_bytes(call("a", f"cat /root/lab/{path}"))
        log = (folder / (label + ".log")).read_text()
        if ("lab direct TCP" in log) != (mode == "direct"):
            raise RuntimeError("transport did not match requested mode")
        with gzip.open(trace) as f:
            data = json.load(f)
        summary = dict(mode=mode, setup_s=setup, elapsed_s=elapsed, warm=warm.decode(), exit=int(result))
        status = json.loads((folder / (label + "-status.json")).read_text())
        if abort:
            resumed = call("a", inspect)
            (folder / (label + "-after.pid")).write_bytes(resumed)
            if result != b"1" or call("b", f"docker ps -aq --filter 'name=^/c4m-app-{name}$'").strip():
                raise ValueError("receiver was not discarded after injection")
            summary.update(check_rollback(data, before, status, name, log, cutover, original, resumed,
                                          reuse=reuse, history=history))
            health = json.loads(call("a", f"c4-migrate health {name}"))
            if not health["healthy"] or health["owner"] != "a":
                raise ValueError("source health check failed after rollback")
        elif data["moves"]:
            summary.update(check_move(data, status, name))
            summary["requestErrors"] = summary["errors"]
            summary.update(performance(data["moves"][0], setup))
            if cutover:
                confirm_cutover(data["moves"][0], log, cutover)
                summary["cutover"] = cutover
        else:
            summary["requestErrors"] = verify_data(data)
        (folder / (label + "-summary.json")).write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary), flush=True)
        return int(not summary["under1s"]) if abort else int(result)
    finally:
        if receiver:
            receiver.stdout.close()
            try:
                # Do not delete a pre-existing ticket if the exclusive write failed.
                call("a", "if cmp -s /run/c4-lab-once -; then rm /run/c4-lab-once; fi", ticket)
            finally:
                receiver.wait(timeout=100)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ssh_config", type=Path)
    parser.add_argument("name", choices=CUTOVER_NAMES)
    parser.add_argument("label")
    parser.add_argument("--rate", type=int, default=20)
    parser.add_argument("--cutover", choices=("exit", "freeze", "overlap"),
                        help="compare source retirement on direct TCP using the frozen-source lab build")
    parser.add_argument("--abort-after-probe", choices=("ssh", "direct"),
                        help="inject a pre-commit failure using the chosen lab transport")
    parser.add_argument("--reuse-on-abort", action="store_true", help="use the optional worker reuse patch")
    parser.add_argument("--prior-trace", type=Path, action="append", default=[],
                        help="prior trace on the same source, in order from an empty ledger")
    args = parser.parse_args()
    prior = []
    for path in args.prior_trace:
        with gzip.open(path) as f:
            prior.append(json.load(f))
    raise SystemExit(run(args.ssh_config, args.ssh_config.parent, args.name, args.label, args.rate,
                         args.cutover, args.abort_after_probe, reuse=args.reuse_on_abort, history=prior))
