"""Optional lab-only HTTP/2 hop across a private tunnel, one process per service."""
import argparse
import json
import subprocess
from pathlib import Path

from wan_fixtures import WAN_NAMES, private_peers


def render(config, name):
    if not config["migration"].get("wanPipeline") or config["hook"] != "/root/lab/handoff.py":
        raise ValueError("requires the WAN lab")
    a, b = private_peers(config)
    port = int(config["workloads"][name]["port"])
    frontend = 10000 + port
    label = "c4-lab" if name == "demo" else "c4-lab-" + name
    if config["node"] == "b":
        return label, f"""global
    user nobody
    group nogroup
defaults
    mode http
    retries 0
    timeout connect 2s
    timeout client 10m
    timeout server 15s
frontend tunnel
    bind {b}:{frontend} proto h2
    http-request deny unless {{ src {a} }}
    http-request return status 204 if {{ path /_warm }}
    default_backend local_app
backend local_app
    server app {b}:{port}
"""
    if config["node"] != "a":
        raise ValueError("expected lab host a or b")
    template = Path(__file__).with_name("haproxy.cfg").read_text()
    template = template.replace("global\n", "global\n    nbthread 1\n", 1)
    template = template.replace("    option http-server-close", "    timeout http-keep-alive 10m")
    template = template.replace("    timeout http-keep-alive 20s\n", "")
    template = template.replace("    server destination {target}:{backend}", """    http-reuse always
    server destination {target}:{frontend} proto h2 pool-purge-delay 10m
frontend warm
    bind 127.0.0.1:{frontend}
    http-request deny unless { path /_warm }
    default_backend b""")
    if name in ("sqlqueue", "bulkqueue") or "ledger2" in config["workloads"]:
        template = template.replace("lua-load gate.lua", "lua-load gate.lua\n    lua-load wan_gate.lua")
        template = template.replace("http-request lua.gate", "http-request lua.wan_gate")
    for key, value in dict(origin=a, target=b, frontend=frontend, backend=port,
                           socket=f"/run/{label}.sock").items():
        template = template.replace("{" + key + "}", str(value))
    return label, template


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workload", choices=WAN_NAMES)
    args = parser.parse_args()
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    prefix, text = render(cfg, args.workload)
    path = Path("/run", prefix + ".cfg")
    with path.open("x") as f:
        f.write(text)
    subprocess.run(["haproxy", "-D", "-p", str(path.with_suffix(".pid")), "-f", str(path)], check=True)
