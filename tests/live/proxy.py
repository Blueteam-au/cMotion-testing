"""Start a separate fail-closed HAProxy for each disposable workload on A."""
import json
import subprocess
from pathlib import Path

config = json.loads(Path("/etc/c4-migrate/config.json").read_text())
if config["node"] != "a" or config["hook"] != "/root/lab/handoff.py":
    raise SystemExit("use only on the disposable lab controller")
for name, workload in config["workloads"].items():
    if name not in ("demo", "sqlite", "sqlmap", "sqlring", "sqlqueue", "bulk", "bulkqueue", "registry", "pocket", "atlas", "atlas2", "churn", "huge", "churn2"):
        raise SystemExit("unexpected workload in test config")
    label = "c4-lab" if name == "demo" else "c4-lab-" + name
    sock = Path("/run", label + ".sock")
    if sock.exists():
        print(f"skipping {name}, {sock} already exists")
        continue
    rendered = Path("haproxy.cfg").read_text()
    if "compose" in workload:
        port = int(workload["compose"]["services"]["api"]["ports"][0]["published"])
        rendered = rendered.replace("timeout server 15s", "timeout server 360s").replace(
            "timeout client 20s", "timeout client 360s")
    else:
        port = workload["port"]
    for variable, value in (
        ("{origin}", config["nodes"]["a"]["address"]),
        ("{target}", config["nodes"]["b"]["address"]),
        ("{frontend}", str(10000 + port)),
        ("{backend}", str(port)),
        ("{socket}", str(sock)),
    ):
        rendered = rendered.replace(variable, value)
    path = Path("/run", label + ".cfg")
    path.write_text(rendered)
    subprocess.run(["haproxy", "-D", "-p", str(path.with_suffix(".pid")), "-f", str(path)], check=True)
