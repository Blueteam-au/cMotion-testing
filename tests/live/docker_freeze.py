"""Exercise a real Docker process using a per-container CRIU config on an idle lab host."""
import json
import subprocess
import tempfile
import time
from pathlib import Path

child = """
from pathlib import Path
import os, time, hashlib
state = os.urandom(16).hex()
memory = os.urandom(64 * 2**20)
digest = hashlib.sha256(memory).hexdigest()
n = 0
with open('/lab/heartbeat', 'a') as f:
    while True:
        n += 1
        print(state, n, digest, file=f, flush=True)
        if Path('/lab/check').exists():
            Path('/lab/done').write_text(f'{state} {n} {hashlib.sha256(memory).hexdigest()}')
            break
        time.sleep(.02)
"""


def docker(*args):
    return subprocess.check_output(["docker", "--host", "unix:///run/docker.sock", *args],
                                   text=True, timeout=45).strip()


def wait(test):
    start = time.monotonic()
    while not test():
        if time.monotonic() - start > 10:
            raise TimeoutError("Docker probe timeout")
        time.sleep(.01)


def exercise(root, image, holder):
    conf = root / "runc.conf"
    conf.write_text("")
    data = root / "data"
    data.mkdir()
    beat = data / "heartbeat"
    cid = docker("run", "-d", "--read-only", "--restart=no", "--network=container:" + holder,
                 "--annotation", "org.criu.config=" + str(conf),
                 "--mount", f"type=bind,src={data},dst=/lab",
                 image, "python", "-B", "-c", child)
    try:
        wait(lambda: beat.exists() and len(beat.read_text().splitlines()) >= 10)
        print(docker("inspect", "--format", "{{json .HostConfig.Annotations}}", cid))
        docker("checkpoint", "create", cid, "test")
        wait(lambda: docker("inspect", "--format", "{{.State.Status}}", cid) == "exited")
        before = beat.read_text()
        identity, n, digest = before.splitlines()[-1].split()
        conf.write_text("leave-stopped\n")
        started = time.monotonic()
        docker("start", "--checkpoint", "test", cid)
        elapsed = time.monotonic() - started
        pid = int(docker("inspect", "--format", "{{.State.Pid}}", cid))
        if pid < 2:
            raise RuntimeError("no valid PID")
        time.sleep(1)
        state = Path(f"/proc/{pid}/stat").read_text().split()[2]
        print(f"docker start returned in {elapsed:.4f}s, state {state}, counter {n}")
        if state != "T" or beat.read_text() != before:
            raise RuntimeError("Docker did not keep this process stopped")
        (data / "check").touch()
        docker("kill", "--signal=CONT", cid)
        done = data / "done"
        wait(lambda: done.exists() and done.stat().st_size > 0)
        resumed = done.read_text().split()
        if resumed != [identity, str(int(n)+1), digest]:
            raise RuntimeError("unexpected restored state")
        print("restored from Docker, stopped for 1s, exact next heartbeat and 64 MiB RAM verified")
    finally:
        docker("rm", "-f", cid)


if __name__ == "__main__":
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    if cfg["hook"] != "/root/lab/handoff.py" or Path("/var/lib/c4-migrate/worker/active.json").exists():
        raise SystemExit("only run on an idle disposable lab host")
    with tempfile.TemporaryDirectory(prefix="frozen-docker-", dir="/run/c4-migrate") as tmp:
        image = cfg["workloads"]["demo"]["image"]
        holder = docker("run", "-d", "--network=none", "--cap-drop=ALL",
                        "--read-only", image, "sleep", "infinity")
        try:
            exercise(Path(tmp), image, holder)
        finally:
            docker("rm", "-f", holder)
