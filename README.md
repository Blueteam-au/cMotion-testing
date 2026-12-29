# cMotion-testing

Tests, benchmarks, NixOS packaging and live migration experiments for [cMotion](https://github.com/Blueteam-au/cMotion). The CLI and migration engine live in the application repository. This repository keeps the [Go suite](tests/go), [two-host lab](tests/live), [qualification reports](docs) and [measurements](docs/results) together.

## Run the suite

Use Git, Make, Python 3.11+ and Go 1.25+ with a C compiler for the race detector. The first run needs authenticated Git access to the private cMotion repository. No cloud account, Nix installation or running containers are needed for these checks.

```sh
make check
make build
./bin/cmotion --help
```

`make check` runs the Go race suite, Python unit tests, formatting checks and Linux builds of the direct transport, frozen-source and reuse experiments. The experiments are applied in order to a temporary copy. `make build` produces the ordinary CLI in `bin/cmotion`.

The suite and Nix package both use the cMotion revision in [flake.lock](flake.lock). The runner caches a clean checkout under `.local/cmotion/<revision>`. To test your own changes, point `CMOTION_SRC` at a checkout, including any uncommitted edits. This skips the fetch. From cMotion-testing with a sibling checkout named `cMotion`, run the following.

```sh
export CMOTION_SRC="$PWD/../cMotion"
make check
make bench BENCHFLAGS='-benchtime=1x'
python3 -B tools/cmotion.py test -run '^TestColdRecoveryRespectsDecision$' -count=1
unset CMOTION_SRC
```

The runner gives `go test` a temporary [overlay](tools/cmotion.py). The tests compile inside `internal/migration` and can call private functions without adding files to the application checkout. `make test-python` runs just the Python suite. See the [benchmark guide](docs/performance.md) for Linux storage requirements and focused runs.

The [GitHub Actions workflow](.github/workflows/check.yml) runs the Python tests with repository access alone. With an optional `CMOTION_READ_TOKEN` Actions secret scoped to read cMotion contents, it also checks out the locked CLI revision and runs `make check build`. Local runs use your Git authentication.

## Native Kubernetes lab

The [native qualification harness](tests/native/README.md) runs two disposable K3s nodes, a stateful process, a stable gateway and a persistent client. It can also verify two local PVCs and SQLite integrity. It requires a matching cMotion checkout with the experimental native plugin.

## Two-host labs

For Ubuntu, Debian and Fedora use the [Linux procedure](tests/live/linux.md). The [compatibility report](docs/linux-validation.md) covers package versions, SELinux, recovery and the effect of disk pressure on clients.

### NixOS and guest setup

Follow the [NixOS installation guide](docs/nixos.md) and [pair example](examples/pair.nix) to deploy cMotion on two hosts.

On an x86-64 Linux builder with flakes enabled, check the pinned inputs or override the CLI with a local checkout. Nix uses `--override-input` independently of the Make variable. Use a Git input to exclude untracked local files.

```sh
nix flake check --no-update-lock-file
nix build --no-update-lock-file
nix flake check --override-input cmotion "git+file://$PWD/../cMotion" --no-write-lock-file
```

To advance the shared source pin, run `nix flake update cmotion`, review the `flake.lock` diff, then rerun `make check` and the pinned Nix checks before committing.

For a disposable pair, run `make guest OUT="$PWD/.local/guest"` once on the workstation. Use a new output directory. Follow the [two-host procedure](tests/live/README.md) to install the same tree on both guests. Neither guest needs private repository access. The command only stages files. It provisions no infrastructure.

## Experiments and results

| Experiment | Procedure | Measurements |
| --- | --- | --- |
| Linux distributions | [Native packages and CRIU](tests/live/linux.md) | [Compatibility and timing](docs/linux-validation.md) |
| Single service and recovery | [Two-host lab](tests/live/README.md) | [Initial runs](docs/validation.md) and [EC2 runs](docs/ec2-validation.md) |
| Multi-service workloads | [Compose lab](tests/live/compose.md) | [Project migration](docs/compose-validation.md) |
| Subsecond admission | [Workloads and settings](docs/subsecond-validation.md) | [Client gaps](docs/results/2026-12-29-subsecond-clients.csv) |
| Sydney to Frankfurt | [WAN lab](tests/live/wan.md) | [Convergence and latency](docs/wan-validation.md) |
| SSH and direct TCP over WireGuard | [Paired comparison](tests/live/wan.md#direct-tcp-comparison-inside-wireguard) | [Transport timings](docs/transport-validation.md) |
| Delayed source retirement | [Frozen-source lab](tests/live/freeze.md) | [Matched trials and rollbacks](docs/freeze-validation.md) and [offline chart](docs/results/2026-12-29-freeze.html) |

The overlap experiment kept all eight Sydney-to-Frankfurt moves below one second. Its median application hold was 646 ms and its worst client gap was 992.68 ms. Both forced WAN rollbacks exceeded one second. These measurements apply to the tested workloads and experimental builds. The [ordinary CLI](https://github.com/Blueteam-au/cMotion/blob/main/docs/design.md) still waits for source exit. See the [vMotion comparison](docs/vmotion.md) for design background.

## Licence

Copyright 2026 Blueteam.au. The suite is licensed under the [Apache License, Version 2.0](LICENSE) (`Apache-2.0`). See [NOTICE](NOTICE) for attribution.

The [lazy restore patch](nix/criu-lazy-parents.patch) and [freezer polling patch](nix/criu-freezer-poll.patch) modify CRIU 4.3.1. Those two patches are distributed under [GPL-2.0-only](nix/CRIU-COPYING), following [CRIU's upstream terms](https://github.com/checkpoint-restore/criu/blob/v4.3.1/COPYING).
