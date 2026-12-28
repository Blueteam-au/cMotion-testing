"""Build the Compose acceptance projects and their matching host configurations."""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

IMAGE = "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"
PORTS = {"atlas": 8080, "pocket": 8081, "atlas2": 8082, "churn": 8083, "huge": 8084, "churn2": 8085}
HIGH_WRITE = ("churn", "churn2", "huge")
WORKERS = ("alpha", "bravo", "charlie", "delta")


def compose(name):
    large = name != "pocket"
    ram, disk, payload = (16384, 65536, 16384) if large else (128, 512, 64)
    if name in HIGH_WRITE:
        disk, payload = 8192, 1024
    root = "/srv/c4-migrate/" + name
    settings, services = {}, {}
    config = {"name": name, "services": services, "x-c4-migrate": settings,
              "volumes": {k: {} for k in ["records", "events", "index"]}}
    mounts = {
        "alpha": {"records": "/data"},
        "bravo": {root + "/store": "/store"},
        "charlie": {"events": "/data", root + "/archive": "/archive"},
        "delta": {"index": "/index"},
    }
    script = Path(__file__).with_name("stack_service.py").read_text()
    for service in (*WORKERS, "api"):
        env = {"SERVICE": service}
        spec = {"image": IMAGE, "command": ["python", "-B", "-c", script],
                "environment": env, "read_only": True}
        settings[service] = {"healthPath": "/state", "matchBody": True}
        if service == "api":
            settings[service]["healthPath"] = "/all"
            env["PEERS"] = " ".join(WORKERS)
            spec.update(ports=[f"{PORTS[name]}:9000"], mem_limit="128m", depends_on=list(WORKERS))
        else:
            targets = mounts[service]
            env.update(TARGETS=" ".join(targets.values()), RAM_MIB=str(ram), PAYLOAD_MIB=str(payload))
            if name in HIGH_WRITE:
                env.update(DIRTY_KIB="2048", RECORD_KIB="64")
            if name == "huge":
                env["HUGE_RAM"] = "1"
            spec.update(expose=["9000"], mem_limit=f"{ram + (2048 if large else 512)}m",
                        volumes=[f"{k}:{v}" for k, v in targets.items()])
            settings[service]["sizeMiB"] = {v: disk for v in targets.values()}
        services[service] = spec
    return config


def render(binary, name):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory, "compose.json")
        path.write_text(json.dumps(compose(name)))
        return json.loads(subprocess.check_output([binary, "compose", str(path)]))[name]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("node", choices=("a", "b", *PORTS))
    parser.add_argument("a", nargs="?")
    parser.add_argument("b", nargs="?")
    parser.add_argument("--binary", default="./c4-migrate")
    parser.add_argument("--second-large", action="store_true", help="add a fresh full-size project on port 8082")
    parser.add_argument("--churn", action="store_true", help="add a 66 GiB high-write project on port 8083")
    parser.add_argument("--second-churn", action="store_true", help="add a separate high-write deployment on port 8085")
    parser.add_argument("--huge-pages", action="store_true", help="add the high-write variant using MADV_HUGEPAGE")
    args = parser.parse_args()
    if args.node in PORTS:
        print(json.dumps(compose(args.node), indent=2))
        return
    if not args.a or not args.b:
        parser.error("both host addresses are required")
    projects = ["atlas", "pocket"]
    if args.second_large:
        projects.append("atlas2")
    if args.churn:
        projects.append("churn")
    if args.second_churn:
        projects.append("churn2")
    if args.huge_pages:
        projects.append("huge")
    print(json.dumps({
        "node": args.node, "controller": "a",
        "nodes": {"a": {"address": args.a}, "b": {"address": args.b, "ssh": "c4-b"}},
        "hook": "/root/lab/handoff.py",
        "workloads": {name: render(args.binary, name) for name in projects},
        "migration": {"stageStopped": True, "maxSeconds": 1200, "maxRounds": 12,
                      "targetDeltaMs": 100, "maxPauseMs": 4500, "overheadMs": 2200},
    }, indent=2))


if __name__ == "__main__":
    main()
