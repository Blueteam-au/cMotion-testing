"""Optional lab experiment on the four explicit huge-page allocations only."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import os
from pathlib import Path
import re
import time

from stack_check import inspect, require
from stack_config import WORKERS

MIB = 1 << 20
MADV_COLLAPSE = 25  # Linux asm-generic/mman-common.h


def payload_region(smaps, size=16384 * MIB):
    require(size in (1024 * MIB, 16384 * MIB), "unexpected huge fixture size")
    matches = []
    for part in re.split(r"(?m)^(?=[0-9a-f]+-[0-9a-f]+ )", smaps):
        lines = part.splitlines()
        if not lines or lines[0].split()[1:] != ["rw-p", "00000000", "00:00", "0"]:
            continue
        start, end = (int(v, 16) for v in lines[0].split()[0].split("-"))
        if end - start != size or start % (2 * MIB):
            continue
        fields = {line.split(":")[0]: line.split()[1:] for line in lines[1:]}
        if "hg" in fields.get("VmFlags", []) and fields.get("Rss") == [str(size // 1024), "kB"]:
            matches.append((start, size))
    require(len(matches) == 1, "expected one fully resident MADV_HUGEPAGE test region")
    return matches[0]


class Region(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("length", ctypes.c_size_t)]


def prepare(name, generation, ram_mib):
    app = "c4m-app-huge." + name
    pid = inspect("container", app)["State"]["Pid"]
    require(pid > 1, "missing test worker")
    fd = os.pidfd_open(pid)
    try:
        info = inspect("container", app)
        labels = info["Config"]["Labels"]
        require(info["State"]["Pid"] == pid and "HUGE_RAM=1" in info["Config"]["Env"]
                and f"RAM_MIB={ram_mib}" in info["Config"]["Env"]
                and labels["com.docker.compose.project"] == "huge"
                and labels["com.docker.compose.service"] == name
                and labels["au.blueteam.c4-migrate.generation"] == generation, "wrong test worker")
        start, size = payload_region(Path(f"/proc/{pid}/smaps").read_text(), int(ram_mib) * MIB)
        advise = ctypes.CDLL(None, use_errno=True).process_madvise
        advise.argtypes = [ctypes.c_int, ctypes.POINTER(Region), ctypes.c_size_t, ctypes.c_int, ctypes.c_uint]
        advise.restype = ctypes.c_ssize_t
        # Bound each synchronous request. Never touch the mutable ring.
        window = 32 * MIB
        for address in range(start, start + size, window):
            region = Region(address, window)
            n = advise(fd, ctypes.byref(region), 1, MADV_COLLAPSE, 0)
            if n < 0:
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code))
            require(n == window, "short process_madvise on test payload")
    finally:
        os.close(fd)


if __name__ == "__main__":
    import sys
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    require(cfg["hook"] == "/root/lab/handoff.py" and "huge" in cfg["workloads"], "disposable lab only")
    services = cfg["workloads"]["huge"]["compose"]["services"]
    sizes = [services[name]["environment"]["RAM_MIB"] for name in WORKERS]
    require(not any(key.startswith("huge.") for key in cfg.get("migration", {}).get("hugePageMiB", {})),
            "disable automatic preparation before using the manual helper")
    start = time.monotonic()
    with ThreadPoolExecutor(len(WORKERS)) as pool:
        list(pool.map(prepare, WORKERS, [sys.argv[1]] * len(WORKERS), sizes))
    print(json.dumps(round((time.monotonic() - start) * 1000)))
