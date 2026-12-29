#!/usr/bin/env python3
"""Print whole-worker CPU counters and available memory once per second."""
from pathlib import Path
import os
import sys
import time

ticks = os.sysconf("SC_CLK_TCK")
print("epoch,busy_seconds,available_kib", flush=True)
for _ in range(int(sys.argv[1])):
    with Path("/proc/stat").open() as f:
        counts = list(map(int, f.readline().split()[1:9]))
    busy = sum(counts) - counts[3] - counts[4]
    with Path("/proc/meminfo").open() as f:
        available = next(int(line.split()[1]) for line in f if line.startswith("MemAvailable:"))
    print(f"{time.time():.3f},{busy / ticks:.3f},{available}", flush=True)
    time.sleep(1)
