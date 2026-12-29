"""Test only. The ledger stays open across every migration."""
import hashlib
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

boot = os.urandom(16).hex()
data = Path("/data")
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8080
payload_mib = int(sys.argv[3]) if len(sys.argv) > 3 else 64
payload = data / "payload"
if not payload.exists():
    with (data / "new-payload").open("wb") as f:
        for _ in range(payload_mib):
            f.write(os.urandom(2**20))
        f.flush()
        os.fsync(f.fileno())
    (data / "new-payload").rename(payload)
if payload.stat().st_size != payload_mib * 2**20:
    raise RuntimeError("invalid payload size")
# Dirty pages for the initial file count against the same cgroup as the
# resident working set. Finish writeback before allocating that working set.
size = int(sys.argv[1]) * 2**20
if sys.argv[4:] == ["huge"]:
    import mmap

    memory = mmap.mmap(-1, size, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    memory.madvise(mmap.MADV_HUGEPAGE)
    for offset in range(0, size, 2**20):
        memory[offset:offset + 2**20] = os.urandom(2**20)
else:
    memory = os.urandom(size)
ring = bytearray(8 * 2**20)
ledger = (data / "ledger").open("a+b", buffering=0)
sequence = ledger.tell() // 4096
state = hashlib.sha256(boot.encode()).digest()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        global state, sequence
        if self.path.startswith("/op/"):
            sequence += 1
            state = hashlib.sha256(state + self.path.encode()).digest()
            offset = (sequence % 128) * 65536
            ring[offset:offset + 65536] = state * 2048
            if ledger.write(state * 128) != 4096:
                raise OSError("short ledger write")
            os.fsync(ledger)
        status = [boot, str(sequence), state.hex(), str(ledger.tell())]
        if self.path == "/verify":
            status.extend(hashlib.sha256(b).hexdigest() for b in (memory, ring))
            for path in (payload, data / "ledger"):
                with path.open("rb") as f:
                    status.append(hashlib.file_digest(f, "sha256").hexdigest())
        body = " ".join(status).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


HTTPServer.request_queue_size = 512
HTTPServer(("0.0.0.0", port), Handler).serve_forever()
