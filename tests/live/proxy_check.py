"""Exercise the actual lab gate and write rules on private Unix sockets."""
import http.client
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import handoff


def exercise(control, frontend):
    def command(cmd):
        return handoff.admin(control, cmd)

    def route(node):
        reply = command(f"experimental-mode on;set var proc.route str({node});get var proc.route")
        if f"value=<{node}>" not in reply:
            raise RuntimeError("route change failed")

    def pace(event, step, delay, ttl):
        msg = dict(version=1, id="a" * 32, node="a", source="a", event=event, round=step,
                   delayMs=delay, leaseMs=ttl)
        result = handoff.handle(msg, command)
        if result["round"] != step or event == "pace" and result["delayMs"] != delay:
            raise RuntimeError("wrong lease acknowledgement")

    def request(method, path, during=None, expected="a"):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3)
            client.connect(frontend)
            start = time.monotonic_ns()
            client.sendall(f"{method} {path} HTTP/1.1\r\nHost: lab\r\nConnection: close\r\n\r\n".encode())
            if during:
                during()
            with http.client.HTTPResponse(client) as response:
                response.begin()
                node = response.read().decode()
                elapsed = (time.monotonic_ns() - start) / 1e6
                print(method, path, node, round(elapsed, 1), "ms")
                if response.status != 200 or node != expected:
                    raise RuntimeError("incorrect backend after gate")
                return elapsed

    route("a")
    pace("pace", 3, 150, 5000)
    if request("GET", "/ping") >= 120 or request("GET", "/verify") >= 120:
        raise RuntimeError("read unexpectedly paced")
    for method in ("POST", "GET"):
        if request(method, "/op/1") < 140:
            raise RuntimeError("write bypassed pacing")

    def cutover():
        time.sleep(0.04)
        route("hold")
        time.sleep(0.24)
        pace("unpace", 3, 0, 0)
        route("b")

    if request("POST", "/op/2", cutover, expected="b") < 270:
        raise RuntimeError("delayed request crossed the hold")
    route("a")
    pace("pace", 4, 150, 200)
    time.sleep(0.25)
    if request("GET", "/op/3") >= 120:
        raise RuntimeError("lease outlived its expiry")
    pace("pace", 5, 250, 5000)

    def release():
        time.sleep(0.05)
        pace("unpace", 5, 0, 0)

    if request("POST", "/op/4", release, expected="a") >= 180:
        raise RuntimeError("a sleeping write still paid the old delay after release")


def main():
    with tempfile.TemporaryDirectory() as temp:
        control, frontend = temp + "/admin", temp + "/proxy"
        # Retain the actual HTTP rules. Use local responses instead of a
        # real origin so no fixture or migration controller is required.
        config = Path("haproxy.cfg").read_text().split("backend a\n")[0]
        config = config.replace("{socket}", control).replace("{origin}:{frontend}", frontend)
        if os.geteuid() != 0:
            config = config.replace("    user nobody\n    group nogroup\n", "")
        for name in "ab":
            config += f"backend {name}\n    http-request return status 200 content-type text/plain string {name}\n"
        path = Path(temp, "proxy.cfg")
        path.write_text(config)
        with subprocess.Popen(["haproxy", "-db", "-f", str(path)]) as proxy:
            try:
                for _ in range(200):
                    if proxy.poll() is not None:
                        raise RuntimeError("HAProxy failed to start")
                    if Path(control).is_socket() and Path(frontend).is_socket():
                        break
                    time.sleep(0.01)
                exercise(control, frontend)
            finally:
                proxy.terminate()


if __name__ == "__main__":
    main()
