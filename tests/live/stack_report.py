"""Recheck successful Compose traces and print timings without host or process identifiers."""
from budget import timing_fields

import argparse
import csv
from datetime import datetime
import gzip
import json
from pathlib import Path
import sys

from stack_check import require, summarize, validate_state, verify
from stack_config import PORTS


def link(after, owner, before, source):
    require(after == before and owner == source, "gap or restart between consecutive migrations")


def continuous(directories):
    for previous, current in zip(directories, directories[1:]):
        left = json.loads((previous / "status.json").read_text())["last"]
        right = json.loads((current / "status.json").read_text())["last"]
        if left["workload"] == right["workload"]:
            link(json.loads((previous / "after.json").read_text()), left["to"],
                 json.loads((current / "before.json").read_text()), right["from"])


def replay(rows, initial, source, target):
    totals = summarize(rows)
    require(source != target and {source, target} == {"a", "b"}
            and rows[0]["route"] == source and rows[-1]["route"] == target
            and totals["switches"] == 1, "expected one handoff")
    previous = None
    for number, row in enumerate(rows, initial + 1):
        require(row["seq"] == number, "non-contiguous acknowledgements")
        require(row["latency"] == (row["end"] - row["start"]) / 1e6 > 0, "incorrect latency")
        if previous is not None:
            require(row["start"] >= previous and row["gap"] == (row["end"] - previous) / 1e6,
                    "incorrect completion gap")
        previous = row["end"]
    return totals


def check_rounds(rounds, sizes):
    require(len(rounds) >= 2, "missing live delta")
    decisions = ["baseline"] + ["continue"] * (len(rounds) - 2) + ["cutover"]
    for index, (sample, decision) in enumerate(zip(rounds, decisions)):
        require(sample["round"] == index and sample["decision"] == decision, "invalid round history")
        for layer in ("memory", "disk"):
            require(sample[layer + "Bytes"] == sizes[f"{layer}-{index}"], "inconsistent transfer size")


def cutover_metrics(job):
    """Keep legacy receipts replayable. All offsets are local to a worker."""
    stops = job.get("sourceStop", {})
    if stops or job.get("finalForecast"):
        expected = {job["workload"] + "." + service for service in job["members"]["memory-final"]}
        require(stops and set(stops) == expected, "missing per-service stop trace")
        for stop in stops.values():
            require(0 <= stop["dumpMs"] <= stop["dockerMs"] <= stop["unmountMs"] and stop["inspections"] > 0,
                    "invalid stop timings")
    huge = job.get("hugePages", {})
    selected = job["policy"].get("hugePageMiB", {})
    require(set(huge) == set(selected), "missing huge-page measurement")
    for key, size in selected.items():
        entry = huge[key]
        require(entry["regionMiB"] == size and 0 <= entry["beforeKiB"] <= entry["afterKiB"] == size * 1024,
                "unexpected huge-page backing")
    forecast = job.get("finalForecast", {})
    pace = job.get("pacing", {})
    if pace:
        require(0 < pace["round"] < len(job["rounds"]) and pace["released"]
                and job["rounds"][pace["round"] - 1].get("paceNext"), "unconfirmed pacing release")
        if job["policy"].get("paceMaxDelayMs"):
            steps = [(i, s["paceDelayMs"]) for i, s in enumerate(job["rounds"]) if s.get("paceDelayMs")]
            require(steps and len(steps) == pace["count"] and steps[-1] == (pace["round"], pace["delayMs"]),
                    "incomplete progressive pacing history")
            for i, delay in steps:
                require(i > 0 and 0 < delay <= job["policy"]["paceMaxDelayMs"]
                        and job["rounds"][i-1].get("nextDelayMs") == delay, "unexpected pacing step")
    return {
        **timing_fields(job),
        "dump_ms": max((v["dumpMs"] for v in stops.values()), default=None),
        "exit_observed_ms": max((v["exitMs"] for v in stops.values() if "exitMs" in v), default=None),
        "docker_confirmed_ms": max((v["dockerMs"] for v in stops.values()), default=None),
        "docker_wakeups": sum(bool(v.get("notified")) for v in stops.values()) if stops else None,
        "inspections": sum(v["inspections"] for v in stops.values()) if stops else None,
        "unmounted_ms": max((v["unmountMs"] for v in stops.values()), default=None),
        "worker_prepare_ms": job["durationMs"].get("prepareHugePages"),
        "ready_ms": job["durationMs"].get("ready"),
        "source_probe_ms": job["durationMs"].get("sourceProbe"),
        "worker_before_kib": sum(v["beforeKiB"] for v in huge.values()) if huge else None,
        "worker_prepared_kib": sum(v["afterKiB"] for v in huge.values()) if huge else None,
        "worker_retries": sum(v.get("retries", 0) for v in huge.values()) if huge else None,
        "forecast_memory_bytes": forecast.get("memory", {}).get("finalBytes"),
        "forecast_disk_bytes": forecast.get("disk", {}).get("finalBytes"),
        "forecast_delta_ms": forecast.get("deltaMs"),
        "forecast_pause_ms": forecast.get("pauseMs"),
        "paced_round": pace.get("round"), "pace_ms": pace.get("elapsedMs"),
        "guard_phase": job.get("guardPhase"),
    }


def report(directory):
    def read(name):
        return json.loads((directory / (name + ".json")).read_text())

    status = read("status")
    job = status["last"]
    name = job["workload"]
    source, target = job["from"]["node"], job["to"]["node"]
    require(name in PORTS and not status.get("active") and job["phase"] == "committed"
            and status["owners"][name] == job["to"], "incomplete migration")
    before, after = read("before"), read("after")
    require(before["route"] == source and after["route"] == target, "incorrect snapshot routes")
    with gzip.open(directory / "client.jsonl.gz", "rt") as trace:
        warm = json.loads(next(trace))
        rows = [json.loads(line) for line in trace]
    initial = before["state"]["seq"]
    validate_state(warm["before"], initial, before["state"])
    totals = replay(rows, initial, source, target)
    require(totals == read("summary"), "summary does not match client trace")
    audit = read("audit")
    verify(before["state"], after["state"], audit, rows[-1]["seq"], job["to"]["generation"])
    mounts = [m["type"] for s in audit["services"].values() for m in s["mounts"].values()]
    require(sorted(mounts) == ["bind"] * 2 + ["volume"] * 3, "incorrect mounts")
    timing, sizes = job["durationMs"], job["bytes"]
    check_rounds(job["rounds"], sizes)
    elapsed = datetime.fromisoformat(job["ended"]) - datetime.fromisoformat(job["started"])
    mode = job["policy"]["diskVerification"]
    require(mode in {"readback", "stream"} and job["policy"]["stageStopped"], "unexpected policy")
    pages = read("huge-pages") if (directory / "huge-pages.json").is_file() else {}
    return {
        "project": name, "from": source, "to": target, "verification": mode,
        "move_ms": round(elapsed.total_seconds() * 1000),
        "live_delta_ms": " ".join(str(r["deltaMs"]) for r in job["rounds"]),
        "live_transfer_ms": " ".join(str(r["transferMs"]) for r in job["rounds"]),
        "live_memory_bytes": " ".join(str(r["memoryBytes"]) for r in job["rounds"]),
        "live_disk_bytes": " ".join(str(r["diskBytes"]) for r in job["rounds"]),
        "memory_base_bytes": sizes["memory-0"], "disk_base_bytes": sizes["disk-0"],
        "baseline_disk_ms": timing["transfer-disk-0"],
        "baseline_readback_bytes": sizes["readback-disk-0"],
        "baseline_readback_ms": timing["readback-disk-0"],
        "memory_final_bytes": sizes["memory-final"], "disk_final_bytes": sizes["disk-final"],
        "drain_ms": timing["drain"], "checkpoint_ms": timing["stop"],
        "final_disk_ms": timing["transfer-disk-final"], "final_readback_ms": timing["readback-disk-final"],
        "final_memory_ms": timing["transfer-memory-final"], "restore_ms": timing["restore"],
        "resume_ms": timing["resume"], "hold_to_ready_ms": timing["holdToReady"],
        "activate_ms": timing["activate"], "writes": totals["writes"],
        "sequence_before": initial, "sequence_after": rows[-1]["seq"],
        "huge_before_kib": pages.get("beforeKiB"), "huge_after_kib": pages.get("afterKiB"),
        "collapse_ms": pages.get("collapseMs"), "prepared_huge_kib": pages.get("preparedKiB"),
        "dirty_bytes_per_write": sum(w.get("dirtyBytes", 65536) for w in after["state"]["services"].values()),
        "ledger_bytes_per_write": sum(w.get("recordBytes", 4096) * len(w["offsets"])
                                      for w in after["state"]["services"].values()),
        "switch_gap_ms": round(totals["switchGapMs"], 3), "max_gap_ms": round(totals["maxGapMs"], 3),
        "max_request_ms": round(totals["maxLatencyMs"], 3), "p99_request_ms": round(totals["p99Ms"], 3),
        **cutover_metrics(job),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directories", nargs="+", type=Path)
    parser.add_argument("--continuous", action="store_true",
                        help="match adjacent snapshots and owner generations within each project")
    args = parser.parse_args()
    records = [report(path) for path in args.directories]
    if args.continuous:
        continuous(args.directories)
    writer = csv.DictWriter(sys.stdout, fieldnames=records[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
