"""Single-use direct worker for the disposable two-host WireGuard lab only."""
import hmac
import json
import os
import socket
import sys
from pathlib import Path

from wan_fixtures import private_peers


def accept_once(cfg, ticket):
    if (cfg["node"] != "b" or cfg["controller"] != "a"
            or cfg["hook"] != "/root/lab/handoff.py" or not cfg["migration"].get("wanPipeline")
            or "ledger2" not in cfg["workloads"] or len(ticket) != 32):
        raise ValueError("expected the WAN test receiver and a one-use ticket")
    a, b = private_peers(cfg)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"wg0\0")
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.settimeout(90)
        listener.bind((str(b), 19090))
        listener.listen(1)
        print("ready", flush=True)
        conn, peer = listener.accept()
    with conn:
        conn.settimeout(8)
        if peer[0] != str(a):
            raise ValueError("unexpected peer")
        data = bytearray()
        while len(data) < 32:
            part = conn.recv(32 - len(data))
            if not part:
                raise EOFError("incomplete ticket")
            data.extend(part)
        if not hmac.compare_digest(data, ticket):
            raise ValueError("invalid ticket")
        conn.settimeout(None)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        os.dup2(conn.fileno(), 0)
        os.dup2(conn.fileno(), 1)
        os.execvp("c4-migrate", ["c4-migrate", "worker"])


if __name__ == "__main__":
    accept_once(json.loads(Path("/etc/c4-migrate/config.json").read_text()), sys.stdin.buffer.read(33))
