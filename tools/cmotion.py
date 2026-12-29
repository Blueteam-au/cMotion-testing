"""Run the companion suite against the locked CLI or a local working tree."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "tests/live"
PACKAGE = Path("internal/migration")


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def read_lock():
    lock = json.loads((ROOT / "flake.lock").read_text())
    inputs = lock["nodes"][lock["root"]]["inputs"]
    return lock, inputs


def pinned_source():
    lock, inputs = read_lock()
    pin = lock["nodes"][inputs["cmotion"]]["locked"]
    rev = pin["rev"]
    dest = ROOT / ".local/cmotion" / rev
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            run("git", "init", "-q", tmp)
            run("git", "fetch", "-q", "--depth=1", pin["url"], rev, cwd=tmp)
            run("git", "checkout", "-q", "--detach", rev, cwd=tmp)
            if not dest.exists():
                Path(tmp).rename(dest)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=dest, text=True)
    changes = subprocess.check_output(["git", "status", "--porcelain"], cwd=dest)
    if head.strip() != rev or changes:
        sys.exit(f"Cached cMotion checkout changed at {dest}. Move it aside or set CMOTION_SRC.")
    return dest


def go_test(source, flags):
    # Add same-package tests to the Go tool's view without writing into cMotion.
    tests = sorted((ROOT / "tests/go").glob("*_test.go"))
    if not tests:
        sys.exit("No tests found in tests/go")
    mapping = {str(source / PACKAGE / path.name): str(path) for path in tests}
    with TemporaryDirectory() as tmp:
        overlay = Path(tmp) / "overlay.json"
        overlay.write_text(json.dumps({"Replace": mapping}))
        run("go", "test", "-overlay", overlay, *flags, "./internal/migration", cwd=source)


def copy_cli(source, dest):
    files = [Path(name) for name in ("go.mod", "main.go", "LICENSE", "NOTICE")]
    files.extend(
        path.relative_to(source)
        for path in (source / "internal").rglob("*.go")
        if not path.name.endswith("_test.go")
    )
    for path in files:
        (dest / path).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source / path, dest / path)


def guest(source, dest):
    # Never include private lab configuration, traces or either Git checkout.
    dest.mkdir(parents=True)
    copy_cli(source, dest / "cmotion")
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "nix", "tests/live"], cwd=ROOT
    ).decode().rstrip("\0").split("\0")
    for name in files:
        path = Path(name)
        if path.suffix in {".nix", ".patch", ".py", ".lua", ".cfg"} or path.name == "CRIU-COPYING":
            (dest / path).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / path, dest / path)
    shutil.copyfile(LIVE / "guest.nix", dest / "flake.nix")
    # Only nixpkgs is fetched by a guest. The application is already staged.
    lock, inputs = read_lock()
    del lock["nodes"][inputs.pop("cmotion")]
    (dest / "flake.lock").write_text(json.dumps(lock, indent=2) + "\n")


def check_patches(source):
    with TemporaryDirectory() as tmp:
        tree = Path(tmp) / "guest"
        guest(source, tree)
        work = tree / "cmotion"
        env = dict(os.environ, GOOS="linux", GOARCH="amd64", CGO_ENABLED="0")
        for name in ("direct", "freeze", "freeze-reuse"):
            run("git", "apply", tree / "tests/live" / f"{name}.patch", cwd=work)
            run("go", "build", "-trimpath", "-o", "cmotion", ".", env=env, cwd=work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("test", "build", "guest", "check-patches"))
    parser.add_argument("flags", nargs=argparse.REMAINDER, help="go test flags or a new guest directory")
    args = parser.parse_args()
    command, flags = args.command, args.flags
    if command == "guest" and len(flags) != 1:
        parser.error("guest needs a new output directory")
    if command in ("build", "check-patches") and flags:
        parser.error(f"{command} takes no arguments")
    local = os.environ.get("CMOTION_SRC")
    source = Path(local).resolve() if local else pinned_source()
    if not (source / "go.mod").is_file() or not (source / PACKAGE / "cli.go").is_file():
        sys.exit(f"Expected a cMotion checkout at {source}. Set CMOTION_SRC to its root.")
    print(f"Using cMotion source at {source}", file=sys.stderr)
    if command == "test":
        go_test(source, flags)
    elif command == "build":
        binary = ROOT / "bin/cmotion"
        run("go", "build", "-trimpath", "-o", binary, ".", cwd=source)
        for name in ("LICENSE", "NOTICE"):
            shutil.copyfile(source / name, binary.parent / name)
    elif command == "guest":
        guest(source, Path(flags[0]))
    elif command == "check-patches":
        check_patches(source)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except OSError as error:
        sys.exit(str(error))
