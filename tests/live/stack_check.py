"""Exercise the full Compose project under writes from B. Run from the workstation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time

from stack_config import HIGH_WRITE, PORTS, WORKERS


def require(value, message):
    if not value:
        raise RuntimeError(message)


def record(service, target, number):
    return hashlib.sha256(f"{service} {target} {number}".encode()).digest()


def expected_ring(service, start, end, width=65536):
    # Reconstruct one slot at a time in physical order, including wraparound.
    digest = hashlib.sha256()
    for slot in range(256):
        latest = end - (end - slot) % 256
        pattern = record(service, "ram", latest) if latest > start else bytes(32)
        digest.update(pattern * (width // 32))
    return digest.hexdigest()


def request(address, port, path):
    conn = http.client.HTTPConnection(address, port, timeout=360 if path == "/verify" else 15)
    try:
        conn.request("POST" if path.startswith("/op/") else "GET", path)
        with conn.getresponse() as resp:
            require(resp.status == 200, f"{path} failed HTTP {resp.status}")
            node = resp.getheader("X-Backend")
            require(node in ("a", "b"), "missing ingress route")
            return node, json.loads(resp.read())
    finally:
        conn.close()


def validate_state(snapshot, seq, before):
    require(snapshot["boot"] == before["boot"] and snapshot["seq"] == seq, "API restarted or lost state")
    require(set(snapshot["services"]) == set(WORKERS), "missing service")
    for name, worker in snapshot["services"].items():
        previous = before["services"][name]
        require(worker["boot"] == previous["boot"] and worker["seq"] == seq, f"{name} state mismatch")
        width = worker.get("recordBytes", 4096)
        dirty = worker.get("dirtyBytes", 65536)
        require(width == previous.get("recordBytes", 4096) and dirty == previous.get("dirtyBytes", 65536)
                and (width, dirty) in ((4096, 65536), (65536, 2**21)), "unexpected write size")
        require(worker["offsets"] == {k: width * seq for k in previous["offsets"]},
                f"{name} file offsets changed")


def writer(address, port):
    route, before = request(address, port, "/all")
    seq = before["seq"]
    validate_state(before, seq, before)
    print(json.dumps({"route": route, "before": before}), flush=True)
    previous = time.monotonic_ns()
    while True:
        seq += 1
        start = time.monotonic_ns()
        route, state = request(address, port, f"/op/{seq}")
        end = time.monotonic_ns()
        validate_state(state, seq, before)
        print(json.dumps({"seq": seq, "route": route, "start": start, "end": end,
                          "latency": (end - start) / 1e6, "gap": (end - previous) / 1e6}), flush=True)
        previous = end
        if select.select([sys.stdin], [], [], 0.01)[0]:
            return


def inspect(kind, name):
    return json.loads(subprocess.check_output(["docker", "--host", "unix:///run/docker.sock",
                                               kind, "inspect", name]))[0]


def huge_page_kib(project):
    total = 0
    for name in WORKERS:
        pid = inspect("container", f"c4m-app-{project}.{name}")["State"]["Pid"]
        lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
        value = next(line.split()[1] for line in lines if line.startswith("AnonHugePages:"))
        total += int(value)
    return total


def audit_volume(project, worker, pid, spec, docker_mount, env, generation):
    payload_mib = int(env["PAYLOAD_MIB"])
    record_bytes = int(env.get("RECORD_KIB", 4)) * 1024
    dest = spec["target"]
    source = Path(docker_mount["Source"])
    require(spec["type"] == docker_mount["Type"] and docker_mount["RW"], f"wrong type for {worker} {dest}")
    if spec["type"] == "bind":
        require(str(source) == spec["source"], "wrong host bind source")
    else:
        name = project + "_" + spec["source"]
        vol = inspect("volume", name)
        require(vol["Driver"] == "local" and vol["Name"] == name and name == docker_mount["Name"]
                and vol["Mountpoint"] == str(source)
                and vol["Labels"]["au.blueteam.c4-migrate.generation"] == generation, "wrong volume")
        require(os.path.samefile(vol["Options"]["device"], source), "wrong volume backing")
    runtime = Path(f"/proc/{pid}/root{dest}")
    require(os.path.ismount(source) and os.path.samefile(source, runtime), "incorrect backing filesystem")
    with (source / "payload").open("rb") as f:
        require(os.fstat(f.fileno()).st_size == payload_mib * 2**20, "wrong payload length")
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    with (source / "ledger").open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        require(size % record_bytes == 0, "truncated ledger")
        count = size // record_bytes
        for i in range(1, count + 1):
            require(f.read(record_bytes) == record(worker, dest, i) * (record_bytes // 32),
                    f"{worker} {dest} invalid entry {i}")
    return {"type": spec["type"], "seq": count, "payloadMiB": payload_mib, "sha256": digest}


def verify_dns(net):
    ports = {int(line.split()[1].split(":")[1], 16) for line in (net / "udp").read_text().splitlines()
             if "0B00007F:" in line}
    flows = [int(re.findall(r"sport=(\d+)", line)[-1])
             for line in (net / "nf_conntrack").read_text().splitlines()
             if "dst=127.0.0.11 " in line and "udp " in line]
    require(len(ports) == 1 and set(flows) <= ports, "stale Docker DNS mapping in new namespace")
    return len(flows)


def audit(project, config):
    services = config["workloads"][project]["compose"]["services"]
    generations = set()
    out = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        for worker, spec in services.items():
            container = inspect("container", f"c4m-app-{project}.{worker}")
            pid = container["State"]["Pid"]
            require(container["State"]["Running"] and pid > 0, f"{worker} is down")
            labels = container["Config"]["Labels"]
            generation = labels["au.blueteam.c4-migrate.generation"]
            generations.add(generation)
            require(labels["com.docker.compose.service"] == worker
                    and labels["com.docker.compose.project"] == project, "wrong service")
            status = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())
            rss = int(status["RssAnon"].split()[0])
            env = spec["environment"]
            required = int(env.get("RAM_MIB", 0)) * 1024 + 256 * int(env.get("DIRTY_KIB", 0))
            require(rss >= required, "missing resident memory")
            mounts = {m["Destination"]: m for m in container["Mounts"]}
            require(len(mounts) == len(spec.get("volumes", [])), "unexpected mount count")
            files = {m["target"]: pool.submit(audit_volume, project, worker, pid, m, mounts[m["target"]],
                                               env, generation)
                     for m in spec.get("volumes", [])}
            out[worker] = {"rssKiB": rss, "mounts": files}
            if worker == "api":
                out[worker]["dnsFlows"] = verify_dns(Path(f"/proc/{pid}/net"))
    require(len(generations) == 1, "split generation")
    for info in out.values():
        info["mounts"] = {dest: future.result() for dest, future in info["mounts"].items()}
    return {"generation": generations.pop(), "services": out}


def verify(before, after, report, seq, generation):
    validate_state(after, seq, before)
    require(report["generation"] == generation, "wrong active generation")
    for name, service in after["services"].items():
        old = before["services"][name]
        require(service["memory"] == old["memory"], f"RAM checksum changed in {name}")
        require(service["files"] == old["files"], f"file checksum changed in {name}")
        require(service["ring"] == expected_ring(name, 0, seq, service.get("dirtyBytes", 65536)),
                f"dirty RAM mismatch in {name}")
        checked = report["services"][name]["mounts"]
        require(set(service["files"]) == set(checked), "missing host verification")
        for dest, checksum in service["files"].items():
            require(checked[dest]["sha256"] == checksum and checked[dest]["seq"] == seq,
                    f"independent volume validation failed at {name} {dest}")


def summarize(rows):
    require(len(rows) >= 2, "too few client samples")
    hops = [b for a, b in zip(rows, rows[1:]) if a["route"] != b["route"]]
    latency = sorted(row["latency"] for row in rows)
    return {"writes": len(rows), "switches": len(hops),
            "switchGapMs": max((row["gap"] for row in hops), default=0),
            "maxGapMs": max(row["gap"] for row in rows), "maxLatencyMs": latency[-1],
            "p99Ms": latency[math.ceil(.99 * len(rows)) - 1]}


def verify_refusal(receipt, events, capacity=False):
    # The last stderr record is the CLI's error, separate from phase events.
    error = ""
    if events and set(events[-1]) == {"error"}:
        error = events[-1]["error"]
        events = events[:-1]
    require(events and all(e["id"] == receipt["id"] for e in events), "unrelated receipt")
    require(receipt["phase"] == "rolled-back" and receipt.get("rounds"), "missing pre-copy rollback")
    if capacity:
        # Recovery reloads the last durable sample. This fixture has room for
        # the baseline only. The old implementation recorded a second full
        # transfer before noticing the shortage on the following pre-dump.
        durations = receipt["durationMs"]
        require("predump: insufficient staging capacity" in error and len(receipt["rounds"]) == 1
                and receipt["rounds"][0]["decision"] == "baseline" and "transfer-memory-0" in durations
                and "transfer-memory-1" not in durations, "expected refusal before sending the first delta")
    else:
        require(receipt["rounds"][-1]["decision"] in {"round-limit", "stalled", "timeout"},
                "expected a convergence refusal")
    require(all(e["phase"] not in {"holding", "stopping", "stopped", "restoring", "staged"} for e in events),
            "traffic held during pre-copy refusal")


def check_continuation(previous_owner, owner, before, current):
    require(previous_owner == owner and before["route"] == owner["node"] == current["route"],
            "previous audit has a different owner")
    validate_state(current["state"], before["state"]["seq"], before["state"])


def drive(args):
    ssh = ["ssh", "-T", "-F", str(args.config), "-oBatchMode=yes"]
    remote = ["python3", "-B", "lab/stack_check.py", args.project]

    def call(node, *cmd):
        return json.loads(subprocess.check_output([*ssh, node, *cmd], timeout=480))

    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    status = call("a", "c4-migrate", "status")
    require(not status.get("active"), "recover interrupted job first")
    source = status["owners"][args.project]["node"]
    target = "b" if source == "a" else "a"
    print(f"{args.project} {source} -> {target}", flush=True)
    if args.previous:
        # The previous destination was just hashed in full. Reuse that
        # exact snapshot only if the deployment and all state still match.
        from stack_report import report
        require(report(args.previous)["project"] == args.project, "different project in previous trace")
        last = json.loads((args.previous / "status.json").read_text())["last"]
        before = json.loads((args.previous / "after.json").read_text())
        check_continuation(last["to"], status["owners"][args.project], before, call("b", *remote, "--state"))
        print("previous full audit matches current generation and state", flush=True)
    else:
        print("hashing source", flush=True)
        before = call("b", *remote, "--snapshot")
    require(before["route"] == source, "unexpected initial route")
    (output / "before.json").write_text(json.dumps(before))
    if args.project in HIGH_WRITE:
        pages = {"beforeKiB": call(source, *remote, "--huge-page-kib")}
        print("anonymous huge pages before move, KiB", pages["beforeKiB"], flush=True)
    trace = output / "client.jsonl"
    with trace.open("w") as records, subprocess.Popen([*ssh, "b", *remote, "--writer"], stdin=subprocess.PIPE,
                                                       stdout=records) as client:
        try:
            for _ in range(200):
                if client.poll() is not None:
                    raise RuntimeError("writer exited prematurely")
                if trace.stat().st_size > 3000:
                    break
                time.sleep(.05)
            else:
                raise RuntimeError("writer failed to warm up")
            if args.collapse:
                pages["collapseMs"] = call(source, "python3", "-B", "lab/stack_huge.py",
                                            status["owners"][args.project]["generation"])
                pages["preparedKiB"] = call(source, *remote, "--huge-page-kib")
                print("preparation under writes", pages, flush=True)
            print("writer active, starting live migration", flush=True)
            if args.interrupt_staged:
                from stack_stage import interrupt
                proof = interrupt(ssh, output, args.project, args.drop_activate)
                failed = True
            elif args.drop_activate:
                with (output / "events.jsonl").open("w") as err:
                    proof = json.loads(subprocess.check_output(
                        [*ssh, "a", "python3", "-B", "lab/stack_stage.py", "lose-activation", args.project], stderr=err))
                failed = False
            else:
                with (output / "events.jsonl").open("w") as err, (output / "result.json").open("w") as out:
                    move = ["c4-migrate"]
                    if args.disk_verification:
                        move += ["--disk-verification", args.disk_verification]
                    if args.delta_ms:
                        move += ["--target-delta-ms", str(args.delta_ms)]
                    moved = subprocess.run([*ssh, "a", *move, "move", args.project, target], stderr=err, stdout=out)
                failed = bool(moved.returncode)
            if args.drop_activate:
                (output / "activation.json").write_text(json.dumps(proof))
            time.sleep(.75)
        finally:
            client.stdin.close()
            client.wait(timeout=30)
    current = call("a", "c4-migrate", "status")
    (output / "status.json").write_text(json.dumps(current))
    if current.get("active") or failed != args.rollback or client.returncode:
        print((output / "events.jsonl").read_text()[-2400:], file=sys.stderr)
    require(not current.get("active"), "incomplete job")
    require(client.returncode == 0, "client lost writes or failed")
    lines = trace.read_text().splitlines()
    warm, rows = json.loads(lines[0]), list(map(json.loads, lines[1:]))
    validate_state(warm["before"], before["state"]["seq"], before["state"])
    first = before["state"]["seq"] + 1
    require(all(row["seq"] == first + i for i, row in enumerate(rows)), "non-contiguous acknowledgements")
    total = summarize(rows)
    print(json.dumps(total), flush=True)
    owner = current["owners"][args.project]
    expected = source if args.rollback else target
    require(owner["node"] == expected and current["last"]["workload"] == args.project, "unexpected owner")
    require(failed == args.rollback, "unexpected migration result")
    require(current["last"]["phase"] == ("rolled-back" if args.rollback else "committed"), "bad receipt")
    require(current["last"]["id"] != (status.get("last") or {}).get("id"), "stale migration receipt")
    events = [json.loads(line) for line in (output / "events.jsonl").read_text().splitlines()
              if line.startswith("{")]
    if args.interrupt_staged:
        witness = json.loads((output / "frozen.json").read_text())
        require(witness["id"] == current["last"]["id"] and witness["node"] == target, "wrong witness")
    elif args.rollback:
        verify_refusal(current["last"], events, capacity=args.expect_capacity)
    else:
        require(any(e["phase"] == "staged" and e["id"] == current["last"]["id"] for e in events),
                "missing stopped barrier")
    if args.drop_activate:
        accepted = [r for r in rows if r["route"] == expected and proof["first"] < r["seq"] <= proof["last"]]
        require(proof["id"] == current["last"]["id"] and proof["node"] == expected and len(accepted) >= 3,
                "missing client evidence during uncertain activation")
    require(total["switches"] == int(not args.rollback) and rows[0]["route"] == source
            and rows[-1]["route"] == expected, "wrong handoff")
    print("checking all memory, mounted files and ledger entries", flush=True)
    with ThreadPoolExecutor(2) as pool:
        inspect_host = pool.submit(call, expected, *remote, "--audit")
        after = call("b", *remote, "--snapshot")
        report = inspect_host.result()
    (output / "after.json").write_text(json.dumps(after))
    (output / "audit.json").write_text(json.dumps(report))
    require(after["route"] == expected, "unexpected final route")
    verify(before["state"], after["state"], report, rows[-1]["seq"], owner["generation"])
    if args.project in HIGH_WRITE:
        pages["afterKiB"] = call(expected, *remote, "--huge-page-kib")
        (output / "huge-pages.json").write_text(json.dumps(pages))
        print("anonymous huge pages after move, KiB", pages["afterKiB"], flush=True)
    with gzip.open(output / "client.jsonl.gz", "wb") as gz:
        gz.write(trace.read_bytes())
    trace.unlink()
    print("all five process tokens, memory, file and ledger checks passed", flush=True)
    (output / "summary.json").write_text(json.dumps(total))
    require(total["maxGapMs"] < args.budget and total["maxLatencyMs"] < args.budget, "client budget exceeded")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("project", choices=PORTS)
    parser.add_argument("--config", type=Path, default=Path("lab.conf"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--previous", type=Path, help="reuse the last verified destination as the next baseline")
    parser.add_argument("--budget", type=int, default=5000)
    parser.add_argument("--delta-ms", type=int)
    parser.add_argument("--disk-verification", choices=("stream", "readback"))
    parser.add_argument("--rollback", action="store_true", help="expect convergence refusal before traffic hold")
    parser.add_argument("--expect-capacity", action="store_true", help="expect refusal before sending a layer")
    parser.add_argument("--interrupt-staged", action="store_true")
    parser.add_argument("--collapse", action="store_true", help="request huge pages before moving the huge fixture")
    parser.add_argument("--drop-activate", action="store_true", help="lose acknowledgement after activation")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--writer", action="store_true")
    group.add_argument("--audit", action="store_true")
    group.add_argument("--snapshot", action="store_true")
    group.add_argument("--state", action="store_true")
    group.add_argument("--huge-page-kib", action="store_true")
    args = parser.parse_args()
    if args.collapse and args.project != "huge":
        parser.error("--collapse applies only to the disposable huge fixture")
    if args.expect_capacity:
        if args.interrupt_staged or args.drop_activate:
            parser.error("capacity refusal cannot be combined with a cutover fault")
        args.rollback = True
    if args.interrupt_staged or args.drop_activate:
        allowed = ("pocket", *HIGH_WRITE)
        if args.project not in allowed or args.delta_ms or args.disk_verification:
            parser.error(f"fault injection requires one of {allowed} with its configured budget")
        if args.rollback:
            parser.error("convergence refusal cannot be combined with a cutover fault")
        args.rollback = args.interrupt_staged
    if not any((args.audit, args.snapshot, args.writer, args.state, args.huge_page_kib)):
        if not args.output:
            parser.error("--output must be a fresh directory")
        drive(args)
        return
    config = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    require(config["hook"] == "/root/lab/handoff.py", "disposable guests only")
    if args.huge_page_kib:
        print(huge_page_kib(args.project))
        return
    if args.audit:
        print(json.dumps(audit(args.project, config)))
        return
    address = config["nodes"]["a"]["address"]
    port = PORTS[args.project] + 10000
    if args.writer:
        writer(address, port)
    elif args.snapshot or args.state:
        route, state = request(address, port, "/verify" if args.snapshot else "/all")
        print(json.dumps({"route": route, "state": state}))


if __name__ == "__main__":
    main()
