"""Verify successful lab traces and emit a CSV without host or process identifiers."""
from budget import timing_fields

import argparse
import csv
import gzip
import json
import sys
from pathlib import Path

from check import verify


def records(d):
    result = verify(d)
    for i, job in enumerate(d["moves"]):
        timings = job["durationMs"]
        sizes = job["bytes"]
        rounds = job["rounds"]
        yield {
            **timing_fields(job),
            "workload": d["workload"],
            "writes_per_second": d["rate"],
            "baseline_disk_mibps": job["policy"].get("baselineDiskMiBps", 0),
            "max_pause_ms": job["policy"]["maxPauseMs"],
            "target_delta_ms": job["policy"]["targetDeltaMs"],
            "move": i + 1,
            "from": job["from"]["node"],
            "to": job["to"]["node"],
            "live_delta_ms": " ".join(str(r["deltaMs"]) for r in rounds),
            "live_transfer_ms": " ".join(str(r["transferMs"]) for r in rounds),
            "memory_base_bytes": sizes["memory-0"],
            "disk_base_bytes": sizes.get("disk-0", 0),
            "memory_final_bytes": sizes["memory-final"],
            "disk_final_bytes": sizes.get("disk-final", 0),
            "drain_ms": timings["drain"],
            "checkpoint_ms": timings["stop"],
            "final_disk_ms": timings.get("transfer-disk-final", 0),
            "final_memory_ms": timings["transfer-memory-final"],
            "restore_ms": timings["restore"],
            "staged_stopped": job["policy"].get("stageStopped", False),
            "resume_ms": timings.get("resume", 0),
            "hold_to_ready_ms": timings["holdToReady"],
            "activate_ms": timings["activate"],
            "client_write_gap_ms": round(1000 * result["writesCutovers"][i], 3),
            "client_ping_gap_ms": round(1000 * result["pingsCutovers"][i], 3),
            "series_writes": result["writes"],
            "series_pings": result["pings"],
            "series_write_gap_max_ms": round(1000 * result["writesMaxGap"], 3),
            "series_ping_gap_max_ms": round(1000 * result["pingsMaxGap"], 3),
            "series_latency_max_ms": round(1000 * result["maxLatency"], 3),
        }


def foreground(d, window):
    """Use the same client-clock window on each trace, before the first pre-dump."""
    verify(d)
    first = d["moves"][0]
    elapsed = first["durationMs"]["transfer-disk-0"]
    start, end = window
    if not (0 <= start < end <= elapsed / 1000):
        raise ValueError("window must end before the first disk pass finishes")
    times = sorted(1000 * (row[2] - row[1]) for row in d["rows"]
                   if row[0] != "/ping" and start <= row[1] < end)
    if not times:
        raise ValueError("no writes in window")
    yield {
        "workload": d["workload"],
        "baseline_disk_mibps": first["policy"].get("baselineDiskMiBps", 0),
        "disk_base_bytes": first["bytes"]["disk-0"],
        "disk_base_ms": elapsed,
        "start_seconds": start,
        "end_seconds": end,
        "writes": len(times),
        **{f"write_p{p}_ms": round(times[(len(times)*p+99)//100 - 1], 3) for p in (50, 95, 99, 100)},
    }


def main(paths, window):
    writer = None
    for path in paths:
        with gzip.open(Path(path), "rt") as f:
            trace = json.load(f)
            rows = foreground(trace, window) if window else records(trace)
        for row in rows:
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("traces", nargs="+", type=Path)
    parser.add_argument("--baseline-window", nargs=2, type=int, metavar=("START", "END"),
                        help="compare writes issued in this client-clock interval in seconds")
    args = parser.parse_args()
    main(args.traces, args.baseline_window)
