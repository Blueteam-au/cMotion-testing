"""Render Docker runtime files for a disposable Linux pair without Nix."""
import argparse
import json
from pathlib import Path

LIBEXEC = "/usr/local/libexec"
PAGING_PATH = "/opt/cmotion/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
CLI = f"""#!/bin/sh
export PATH={PAGING_PATH}
export C4_MIGRATE_LOCAL_PAGING=1
exec {LIBEXEC}/cmotion "$@"
"""


def runc_script(slot):
    # Mirror nix/module.nix. Use only the marker for this service's slot.
    return f"""#!/bin/bash
set -eu
export PATH={PAGING_PATH}
args=()
for arg in "$@"; do
    args+=("$arg")
    if [[ "$arg" == restore && -f {slot}/work/paging ]]; then
        : > {slot}/work/runtime
        args+=(--lazy-pages)
    fi
done
exec runc "${{args[@]}}"
"""


def render(directory, slots=0, paging=False):
    directory.mkdir(mode=0o700)
    runtimes = {}
    if paging:
        (directory / "cmotion").write_text(CLI)
    for suffix in [""] + [f"-{i}" for i in range(slots)]:
        slot = f"/run/c4-migrate/slot{suffix}"
        options = {"Root": "/run/docker/runtime-runc", "SystemdCgroup": True,
                   "CriuImagePath": f"{slot}/fin"}
        if paging:
            script = f"cmotion-runc{suffix}"
            (directory / script).write_text(runc_script(slot))
            options.update(BinaryName=f"{LIBEXEC}/{script}", CriuWorkPath=f"{slot}/work")
        runtimes[f"c4-restore{suffix}"] = {"runtimeType": "io.containerd.runc.v2", "options": options}
    config = {"experimental": True, "runtimes": runtimes}
    (directory / "daemon.json").write_text(json.dumps(config, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new output directory")
    parser.add_argument("--slots", type=int, choices=range(9), default=0, help="additional Compose slots")
    parser.add_argument("--paging", action="store_true", help="local paging with patched CRIU in /opt/cmotion/bin")
    args = parser.parse_args()
    render(args.directory, args.slots, args.paging)
