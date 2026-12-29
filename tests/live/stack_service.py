"""Disposable Compose workload. All mutations arrive through the API."""
import hashlib
import http.client
import json
import mmap
import os
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

name = os.environ["SERVICE"]
peers = os.environ.get("PEERS", "").split()
boot = os.urandom(16).hex()
chunk = 2**20
dirty_bytes = int(os.environ.get("DIRTY_KIB", 64)) * 1024
record_bytes = int(os.environ.get("RECORD_KIB", 4)) * 1024


def peer(service, path):
    # Fresh DNS lookup for each request. Drain and close the backend socket
    # before acknowledging the corresponding API operation.
    client = http.client.HTTPConnection(service, 9000, timeout=300 if path == "/verify" else 10)
    try:
        client.request("POST" if path.startswith("/op/") else "GET", path)
        with client.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"{service} HTTP {response.status}")
            return json.loads(response.read())
    finally:
        client.close()


def prepare(root, size):
    path = root / "payload"
    if not path.exists():
        tmp = root / "new-payload"
        with tmp.open("wb") as f:
            for i in range(size):
                f.write(os.urandom(chunk))
                if (i + 1) % 64 == 0:
                    f.flush()
                    os.fdatasync(f)
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            f.flush()
            os.fsync(f)
        tmp.rename(path)
    if path.stat().st_size != size * chunk:
        raise RuntimeError("payload size changed")
    return (root / "ledger").open("a+b", buffering=0)


ledgers = {}
if peers:
    counts = {peer(p, "/state")["seq"] for p in peers}
else:
    length = int(os.environ["RAM_MIB"]) * chunk
    memory = mmap.mmap(-1, length, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    if os.environ.get("HUGE_RAM") == "1":
        memory.madvise(mmap.MADV_HUGEPAGE)
    for offset in range(0, length, chunk):
        memory[offset:offset + chunk] = os.urandom(chunk)
    ring = bytearray(256 * dirty_bytes)
    ring_view = memoryview(ring)
    for target in os.environ["TARGETS"].split():
        ledgers[target] = prepare(Path(target), int(os.environ["PAYLOAD_MIB"]))
    counts = {f.tell() // record_bytes for f in ledgers.values() if f.tell() % record_bytes == 0}
if len(counts) != 1:
    raise RuntimeError("inconsistent ledgers")
sequence = counts.pop()
ring_start = sequence  # A cold start reopens the ledger with an empty RAM ring.
if any(f.tell() != sequence * record_bytes for f in ledgers.values()):
    raise RuntimeError("partial ledger record")


def record(service, target, number):
    return hashlib.sha256(f"{service} {target} {number}".encode()).digest()


def state(verify=False):
    status = {"boot": boot, "seq": sequence, "offsets": {k: v.tell() for k, v in ledgers.items()}}
    if ledgers:
        status.update(dirtyBytes=dirty_bytes, recordBytes=record_bytes)
    if verify and not peers:
        status["memory"] = hashlib.sha256(memory).hexdigest()
        status["ringStart"] = ring_start
        status["ring"] = hashlib.sha256(ring).hexdigest()
        status["files"] = {}
        for target in ledgers:
            with (Path(target) / "payload").open("rb") as f:
                status["files"][target] = hashlib.file_digest(f, "sha256").hexdigest()
    return status


class Handler(BaseHTTPRequestHandler):
    def reply(self, value):
        body = json.dumps(value, sort_keys=True).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/state":
            self.reply(state())
        elif self.path in ("/all", "/verify"):
            result = state(self.path == "/verify")
            if peers:
                with ThreadPoolExecutor(len(peers)) as pool:
                    result["services"] = dict(zip(peers, pool.map(lambda p: peer(p, self.path), peers)))
            self.reply(result)
        else:
            self.send_error(404)

    def do_POST(self):
        global sequence
        number = sequence + 1
        if self.path != f"/op/{number}":
            self.send_error(409)
            return
        replies = {}
        if peers:
            for service in peers:
                replies[service] = peer(service, self.path)
                if replies[service]["seq"] != number:
                    raise RuntimeError("sequence divergence")
        else:
            offset = (number % 256) * dirty_bytes
            # A multi-MiB temporary can extend and shrink an adjacent
            # anonymous mapping, marking unchanged pages soft-dirty.
            pattern = record(name, "ram", number) * 2048
            for start in range(offset, offset + dirty_bytes, len(pattern)):
                ring_view[start:start + len(pattern)] = pattern
            for target, f in ledgers.items():
                if f.write(record(name, target, number) * (record_bytes // 32)) != record_bytes:
                    raise OSError("short write")
                os.fsync(f)
        sequence = number
        result = state()
        if peers:
            result["services"] = replies
        self.reply(result)

    def log_message(self, *args):
        pass


HTTPServer.request_queue_size = 512
HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
