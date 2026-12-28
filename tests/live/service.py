"""Test only. The ledger stays open across every migration."""
import hashlib
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

boot = os.urandom(16).hex()
memory = os.urandom(int(sys.argv[1]) * 2**20)
ring = bytearray(8 * 2**20)
data = Path("/data")
payload = data / "payload"
if not payload.exists():
    payload.write_bytes(os.urandom(64 * 2**20))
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
            status.extend(hashlib.sha256(b).hexdigest() for b in (
                memory, ring, payload.read_bytes(), (data / "ledger").read_bytes()
            ))
        body = " ".join(status).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


HTTPServer.request_queue_size = 512
HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
