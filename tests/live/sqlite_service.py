"""Single-writer SQL workload. The same connection remains open across moves."""
import hashlib
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

boot = os.urandom(16).hex()
memory = os.urandom(int(sys.argv[1]) * 2**20)
ring = bytearray(8 * 2**20)
payload = Path("/data/payload")
if not payload.exists():
    payload.write_bytes(os.urandom(64 * 2**20))
db = sqlite3.connect("/data/records.sqlite", isolation_level=None)
if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
    raise RuntimeError("expected rollback journal")
db.execute("PRAGMA synchronous=FULL")
db.execute("CREATE TABLE IF NOT EXISTS entries (seq INTEGER PRIMARY KEY, data BLOB NOT NULL)")
sequence = db.execute("SELECT count(*) FROM entries").fetchone()[0]
state = hashlib.sha256(boot.encode()).digest()


def verify():
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("SQLite integrity check failed")
    h = hashlib.sha256()
    count = 0
    for seq, data in db.execute("SELECT seq, data FROM entries ORDER BY seq"):
        count += 1
        if seq != count or len(data) != 4096:
            raise RuntimeError("bad sequence or record size")
        h.update(data)
    if count != sequence:
        raise RuntimeError("database counter differs from process memory")
    return h.hexdigest()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        global state, sequence
        if self.path.startswith("/op/"):
            digest = hashlib.sha256(state + self.path.encode()).digest()
            db.execute("INSERT INTO entries VALUES (?, ?)", (sequence + 1, digest * 128))
            sequence += 1
            state = digest
            offset = (sequence % 128) * 65536
            ring[offset:offset + 65536] = state * 2048
        status = [boot, str(sequence), state.hex(), str(sequence * 4096)]
        if self.path == "/verify":
            status.extend(hashlib.sha256(b).hexdigest() for b in (
                memory, ring, payload.read_bytes()
            ))
            status.append(verify())
        body = " ".join(status).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


HTTPServer.request_queue_size = 512
HTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
