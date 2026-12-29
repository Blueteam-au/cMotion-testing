# Two-host acceptance test

For Ubuntu, Debian or Fedora, follow the [Linux host setup and tests](linux.md). The instructions below use NixOS.

Run this only on disposable, compatible x86-64 guests. The test controls Docker, mounts private ext4 files and can deliberately interrupt a migration. The HAProxy instance on A is a test fixture. It accepts unauthenticated synthetic writes from the lab network. A production traffic adapter must meet the [handoff contract](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md#handoff-contract).

For a one-way, intercontinental test with a source-local client, follow the [WAN procedure](wan.md).

The [frozen-source experiment](freeze.md) compares three cutover sequences and injects a failure after the receiver passes its health check. It requires a separate lab build.

## Prepare the lab

Use two hosts with at least 4 vCPUs, 16 GiB RAM and 24 GiB encrypted storage. Keep both hosts in the same zone for comparison to the [recorded results](../../docs/validation.md). Use private IPv4 addresses. Allow SSH from the operator and A to B. The NixOS lab module opens TCP 8080–8085 and 18080–18085 locally. Restrict these ports to the pair using an external firewall and allow only the ports needed by the chosen projects. Never expose this lab to the internet.

The operator needs Python 3.11+, SSH and two host aliases `a` and `b` in `lab.conf`, each with a verified host key and administrative login. The test script runs the writer on B and controls A from the workstation. Neither guest needs an unrestricted login to the other.

From the root of the cMotion-testing checkout, prepare **one** guest tree on the workstation. Use a fresh output directory. With no override the command fetches the cMotion revision in [flake.lock](../../flake.lock).

```sh
make guest OUT="$PWD/.local/guest"
```

To qualify uncommitted changes, append `CMOTION_SRC=/absolute/path/to/cMotion`. The output contains the CLI sources under `cmotion/`, the guest flake, the pinned nixpkgs input, CRIU patches and tracked lab scripts. Neither guest needs access to private Git repositories. Use the same source for any workstation `make build` step.

1. Use fresh guests with a working `/etc/nixos/configuration.nix`, including hardware, storage and network configuration. Copy the **contents** of the generated directory to an empty directory such as `/etc/c4-lab-system` on each guest. Add the guest's own `configuration.nix` and its local imports there. Keep private keys outside the directory and Nix store. The [host module](host.nix) enables both optional acceleration paths.
2. Generate a dedicated worker key on A. Install its **public** key on B using the module's `workerPublicKey` option and limit `workerSourceAddress` to A's private address. For this lab `key.nix` on A is an empty module `{}`. On B it has the following form.

```nix
{
  services.cmotion.workerPublicKey = "ssh-ed25519 REPLACE_WITH_PUBLIC_KEY";
  services.cmotion.workerSourceAddress = "10.42.0.11";
}
```

3. Configure a `c4-b` OpenSSH alias for root on A with B's private host address, root user, `IdentitiesOnly yes`, `ForwardAgent no`, `StrictHostKeyChecking yes` and the dedicated identity file. Pin B's verified host key in known_hosts. See the equivalent [declarative example](../../examples/pair.nix).
4. In the copied tree on each guest, set `NODE` to `a` or `b`. Substitute both private addresses below. Render the configurations from the same checkout. The scripts themselves are part of the workload fingerprint.

```sh
python3 tests/live/config.py "$NODE" 10.42.0.11 10.42.0.12 1024 512 --sqlite --bulk > tests/live/config.json
nixos-rebuild switch --flake .#test --no-update-lock-file
```

If the base image lacks Python, render the JSON on the workstation and copy it over before the build. Reboot both guests if necessary to run the selected kernel. On each guest, install the lab scripts and pre-pull the shared image.

```sh
install -d -m 700 /root/lab
cp tests/live/*.py tests/live/*.cfg tests/live/*.lua /root/lab/
install -o root -g root -m 700 tests/live/handoff.py /root/lab/handoff.py
docker pull "$(jq -r '.workloads.demo.image' /etc/c4-migrate/config.json)"
cmotion validate
criu check
criu check --feature mem_dirty_track
```

The current lab defaults to `--profile balanced` with a 500 ms preferred pause and a 999 ms ceiling. Append `--subsecond-policy` to retain the 35 ms residual transfer target from the older 16 GiB trial. Add `--stage-stopped` on both hosts to verify the frozen boundary before each resume. The settings are lab measurements, so qualify your own overhead and client budget independently. Changing the controller policy leaves the workload definition unchanged.

To assess application tail latency during a cold baseline, compare a fresh run with `--baseline-disk-mibps 80` against an unrestricted run under the same cache and storage conditions. Keep the original per-request traces. This option paces only the initial disk payload.

## Run the Compose lab

Use separate disposable guests for this variant. Follow the same SSH and firewall setup above. Use the [Compose acceptance procedure](compose.md) in place of the single-service configuration and commands. The large projects require considerably more storage and memory.

## Run the workloads

From `/root/lab` on A, start the proxy. It starts closed. Bootstrap creates a new, empty disk. Use `cold-start` to start a previously stopped service. Use `route` on a healthy existing owner after a proxy restart.

```sh
cd /root/lab
python3 proxy.py
cmotion bootstrap demo a
cmotion health demo
cmotion check demo b
```

The lab proxy treats `GET /op/<number>` as a write for the single-container fixtures. It also paces POSTs, including the Compose writer. Reads such as `/ping` and `/verify` bypass the write delay. All requests still wait during a hold.

Run `python3 -B proxy_check.py` from the lab directory with HAProxy on the path. This checks both write methods, unpaced reads, release while waiting, expiry and switching owners during a delay. The check creates a separate proxy on temporary Unix sockets and uses local responses.

From the repository root on the workstation, run an alternating series. The optional budget is in milliseconds. The default is 1,000. The script exits unsuccessfully if the maximum latency, either maximum completion gap or the controller hold through activation reaches the budget. The budget applies to the **entire client trace**, including pre-copy.

```sh
python3 -B tests/live/check.py demo.json.gz 8 100 --ssh-config lab.conf --budget-ms 1000
python3 -B tests/live/check.py demo.json.gz --budget-ms 1000
```

Repeat with `sqlite` at 40 writes/s and `bulk` at 100 writes/s. On A stop the previous service, e.g. `cmotion stop demo SIGINT`, and bootstrap each new service before running its series. On the workstation use a new output file per run.

```sh
python3 -B tests/live/check.py sqlite.json.gz 8 40 --ssh-config lab.conf --workload sqlite --budget-ms 1000
python3 -B tests/live/check.py bulk.json.gz 8 100 --ssh-config lab.conf --workload bulk --budget-ms 1000
python3 -B tests/live/report.py demo.json.gz sqlite.json.gz bulk.json.gz > results.csv
```

For two cold baseline runs with disk transfers longer than 20 seconds, use `python3 -B tests/live/report.py --baseline-window 2 20 unrestricted.json.gz paced.json.gz`. This selects writes issued between seconds 2 and 20 after client startup. Use the same interval and write rate for both runs.

There are no retries. Writes use fresh HTTP connections and pings use a single persistent connection through HAProxy. Verify checks the owner sequence on **both** streams. It replays every accepted operation, checks each returned sequence number, hash and offset, and compares the final RAM and disk snapshots. A trace starting at zero includes a full ledger check. When resuming a test on existing data, verify the complete history in order, starting at bootstrap.

```sh
python3 -B tests/live/audit.py first.json.gz second.json.gz third.json.gz
```

The history audit covers data only and counts failed runs separately. Each trace needs initial and final snapshots. A cold restart between runs can change the process identity. Unrecorded writes between traces invalidate the audit. Keep raw traces private. The CSV omits process and controller identifiers.

If a client received an error, use `audit.py --acknowledged-only` to diagnose data integrity separately. The audit counts request errors, requires every attempted operation ID exactly once and checks that replaying the acknowledged writes accounts for the entire ledger. A failed request that changed the ledger causes the replay to fail. Keep the original failed result in the benchmark. See the [EC2 overload test](../../docs/ec2-validation.md#overload-and-recovery) for an example.

## Negative tests

Use only the disposable lab with the named service active. Read `cmotion status` after each failure. Do not start another migration until recovery has finished.

- To exercise nonconvergence, use `python3 -B tests/live/check.py stalled.json.gz 1 100 --ssh-config lab.conf --target-delta-ms 1 --expect-refusal`. The 1 ms target may be reachable on different hardware. The verifier accepts convergence limits, measured application pressure or an enforced readiness forecast above budget. All require a rollback before the gate closes. Check the receipt to distinguish causes.
- On A, create `/run/c4-lab-drop-hold` or `/run/c4-lab-drop-activate` immediately before one move. The hook applies the action, removes the marker and drops its acknowledgement. Expect rollback for a failed hold and committed ownership for an ambiguous activation. Use `cmotion recover` for pending work.
- On A, `python3 interrupt.py restoring` kills only the controller it started, checks the pending job and leaves it for `cmotion recover`. Other phases include `preparing`, `stopped`, `staged` and `cleaning`. Compare the printed snapshot with `/verify` through the proxy after recovery, with no concurrent requests. The `staged` test requires `--stage-stopped` and must roll back. The `cleaning` phase must preserve target ownership.
- A reboot destroys RAM and staged images. For a deliberate reboot drill preserve the journal and original disk, try `recover` first, then follow the [explicit cold recovery procedure](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md#incident-recovery). Check all durable records again. Do not replace the volume.

## Observe the stopped receiver

Use `--stage-stopped` and the accelerated lab module. Start `demo` and leave it idle. Run the following on the workstation. This **deliberately pauses the controller**, holds traffic and extends the migration beyond its budget. Exclude this run from performance measurements.

```sh
python3 -B tests/live/witness.py --ssh-config lab.conf --workload demo
```

For a larger allocation, stop `demo` and start `bulk` first. Then repeat with `--workload bulk`. Neither service should have client traffic during this test.

The probe pauses only the controller it launched at the `staged` receipt. It checks the worker reservation, Docker generation and receiver PID, samples the kernel state and resident memory, and waits for local page loading to finish. The controller then continues the move. The probe compares the two complete application snapshots. The standard controller never adds this deliberate delay.

For a separate one-host Docker check, run `python3 -B /root/lab/docker_freeze.py` on an idle guest. It uses the experimental Docker checkpoint commands and a private network holder. It writes a per-container CRIU configuration between checkpoint and restore, verifies that the heartbeat is stopped, sends `SIGCONT` and checks the next counter and memory hash. The probe removes its own test containers on exit. The cross-host implementation uses the named runtime and verified image chain instead of Docker's default checkpoint storage.

## Isolate CRIU behavior

From the generated system tree on an idle guest, first time stock CRIU, then the pinned local paging build. These tests allocate memory in both the process and the private tmpfs. Use a guest with ample headroom. They never time Docker, volume handoff or traffic routing.

```sh
python3 -B tests/live/frozen.py --memory 1024 --parents 3 --hold-ms 1000
nix build .#paging-criu --no-update-lock-file -o result-paging
PATH="$PWD/result-paging/bin:$PATH" python3 -B tests/live/frozen.py --lazy --memory 2048 --parents 3 --hold-ms 1000
PATH="$PWD/result-paging/bin:$PATH" python3 -B tests/live/frozen.py --lazy --memory 2304 --parents 6 --hold-ms 1
```

The probe checks the stopped PID and unchanged heartbeat, resumes the process, then verifies the random allocation and mutable ring. The short hold exercises page faults while background loading is still active.

When finished, collect the receipts, stop the lab services with the controller and destroy the disposable guests, disks, temporary keys and network rules.
