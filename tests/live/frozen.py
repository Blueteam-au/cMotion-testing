"""Isolated local CRIU timing probe for a disposable guest. No Docker or network."""

import argparse
import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def heartbeat(mib):
    identity = os.urandom(16).hex()
    blob = os.urandom(mib * 2**20)
    ring = bytearray(8 * 2**20)
    Path("initial").write_text(hashlib.sha256(blob).hexdigest())
    seq = 0
    with open("beats", "a") as beats:
        while True:
            if Path("verify").exists():
                # Touch distant pages before the sequential background copy can finish.
                for offset in range(len(blob) - 4096, 0, -2**20):
                    _ = blob[offset]
                with open("verified", "w") as out:
                    print(identity, seq, hashlib.sha256(blob).hexdigest(),
                          hashlib.sha256(ring).hexdigest(), file=out)
                return
            seq += 1
            offset = (seq % 128) * 65536
            ring[offset:offset + 65536] = hashlib.sha256(str(seq).encode()).digest() * 2048
            print(identity, seq, file=beats, flush=True)
            time.sleep(0.02)


def wait_for(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.005)
    raise TimeoutError("probe did not reach expected state")


def probe(root, args):
    script = str(Path(__file__).resolve())
    cmd = [sys.executable, "-B", script, "--child", "--memory", str(args.memory)]
    process = subprocess.Popen(cmd, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    pid = process.pid
    lazy = None
    work = root / "work"
    work.mkdir()
    try:
        wait_for(lambda: (root / "beats").exists())
        previous = []
        for i in range(args.parents + 1):
            time.sleep(0.15)
            current = root / f"layer{i}"
            current.mkdir()
            op = "pre-dump" if i < args.parents else "dump"
            subprocess.run(["criu", op, "-t", str(pid), "--track-mem", "-D", str(current),
                            "-o", "dump.log", *previous], cwd=root, check=True, timeout=60)
            previous = ["--prev-images-dir", "../" + current.name]
        process.wait(timeout=5)
        before = (root / "beats").read_text().splitlines()[-1].split()
        flags = []
        if args.lazy:
            lazy = subprocess.Popen(["criu", "lazy-pages", "-D", str(current), "-W", str(work),
                                     "-o", "lazy.log"], cwd=root)
            wait_for(lambda: (work / "lazy-pages.socket").is_socket(), 5)
            flags = ["--lazy-pages"]
        start = time.monotonic()
        subprocess.run(["criu", "restore", "-D", str(current), "-W", str(work),
                        "-o", "restore.log", "--restore-detached", "--leave-stopped",
                        "--pidfile", str(root / "restored"), *flags], cwd=root, check=True, timeout=60)
        print(f"Restore to stopped state took {time.monotonic() - start:.4f} seconds", flush=True)
        if int((root / "restored").read_text()) != pid:
            raise RuntimeError("restored PID changed")
        time.sleep(args.hold_ms / 1000)
        if Path(f"/proc/{pid}/stat").read_text().split()[2] != "T":
            raise RuntimeError("restore was not stopped")
        if (root / "beats").read_text().splitlines()[-1].split() != before:
            raise RuntimeError("process ran while stopped")
        (root / "verify").touch()
        os.kill(pid, signal.SIGCONT)
        if lazy and lazy.wait(timeout=30) != 0:
            raise RuntimeError("paging failed")
        wait_for(lambda: (root / "verified").exists() and (root / "verified").stat().st_size > 0)
        identity, seq, digest, ring_hash = (root / "verified").read_text().split()
        if identity != before[0] or int(seq) < int(before[1]) or digest != (root / "initial").read_text():
            raise RuntimeError("identity, counter or immutable RAM mismatch")
        ring = bytearray(8 * 2**20)
        for n in range(1, int(seq) + 1):
            offset = (n % 128) * 65536
            ring[offset:offset + 65536] = hashlib.sha256(str(n).encode()).digest() * 2048
        if ring_hash != hashlib.sha256(ring).hexdigest():
            raise RuntimeError("dirty RAM mismatch")
        print(f"PID, sequence {seq}, {args.memory} MiB RAM and mutable ring verified")
    finally:
        cmdline = Path(f"/proc/{pid}/cmdline")
        try:
            if script.encode() in cmdline.read_bytes().split(b"\0"):
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except FileNotFoundError:
            pass
        if lazy and lazy.poll() is None:
            lazy.terminate()
            lazy.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--memory", type=int, default=1024)
    parser.add_argument("--parents", type=int, choices=range(0, 17), default=3)
    parser.add_argument("--hold-ms", type=int, default=1000)
    parser.add_argument("--lazy", action="store_true")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    opts = parser.parse_args()
    if opts.child:
        heartbeat(opts.memory)
    else:
        with tempfile.TemporaryDirectory(prefix="freeze-", dir="/run/c4-migrate") as path:
            probe(Path(path), opts)
