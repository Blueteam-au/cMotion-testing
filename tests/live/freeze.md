# Retire the source after activation

This experiment is confined to disposable x86-64 Linux guests and the single-threaded synthetic HTTP services in this directory. It depends on one controller, one foreground writer, exclusive ingress control, a private network namespace, cgroup v2 and a dedicated ext4 volume tracked by dm-era. Use the [recorded measurements](../../docs/freeze-validation.md) to compare the three sequences. Applying the patch changes the normal exit requirement. Keep the resulting binary out of production.

## What changes during cutover

| Mode | Work while ingress is held | Work after activation |
|---|---|---|
| `exit` | Final checkpoint, process exit, Docker confirmation and unmount | Remove the stopped source |
| `freeze` | Final checkpoint with CRIU `leave-stopped`, check the stopped task, freeze the cgroup, then freeze ext4 | Thaw the filesystem while the task remains frozen, kill the exact container, confirm exit and unmount |
| `overlap` | After draining requests and probing the source, start the ext4 freeze alongside the final checkpoint. Wait for both, check the stopped task and freeze the cgroup | Same retirement as `freeze` |

Every mode copies live deltas before the hold. The frozen modes require a successful filesystem freeze before sending final data. The disk stays mounted. cMotion reads the tracked blocks from that device and checks receiver readback. The experiment does not create an independent disk snapshot. During the handoff cMotion rechecks the task and cgroup state, saved freeze phase and device identity. The evidence for the filesystem freeze is the successful ioctl and the recorded phase. An outside administrator could invalidate that evidence by thawing the volume.

The receiver starts behind the closed ingress gate. cMotion verifies the receiver digest and checks the source fence again before committing ownership and activating the route. On a pre-commit failure it must discard the receiver before it can thaw the original writer. A committed handoff must finish on the destination. Never manually resume the old process after ownership has changed.

The overlap test depends on a quiescent application once all requests have drained. Background writes or application activity during restore can violate that assumption or block on the filesystem freeze. The cgroup and the filesystem controls are local to one kernel. This test does not establish a durable fence across reboots, independent controllers, external side effects or faults during cleanup.

## Setup

1. Prepare fresh private WireGuard peers using the network settings in the [WAN lab setup](wan.md#direct-tcp-comparison-inside-wireguard). Use the patch and configuration commands below for this experiment. The complete series keeps many independent workloads alive. The recorded hosts each had 8 vCPUs, 32 GiB of RAM, a 64 GiB root volume and 24 GiB of tmpfs staging capacity.
2. Start in the root of an unpatched [guest tree](README.md#prepare-the-lab) on each host. Apply each patch once before building or bootstrapping any service. Set `NODE` to `a` or `b`. Leave the ordinary restricted SSH worker available for recovery. The patch adds a CRIU configuration annotation when the source container is created.
3. On B allow the proxy ports 18080 through 18106 and the single-use receiver on 19090 only from A inside WireGuard. Use the same TCP settings and warmed HTTP/2 path for all trials. Keep the controller and client on A.

```sh
patch -d cmotion -p1 < tests/live/direct.patch
patch -d cmotion -p1 < tests/live/freeze.patch
python3 -B tests/live/config.py "$NODE" 10.242.99.1 10.242.99.2 512 1024 \
  --wan-pipeline --transport-pairs --freeze-trials --auto-recover \
  --long-baseline --compress-final-memory --target-delta-ms 380 \
  --max-latency-ms 350 --max-in-flight 32 > tests/live/config.json
```

After activating both guests, check `cmotion validate` and confirm `cmotion lab-cutover-version` prints `frozen-source-v1`. Verify matching worker hashes. In `/root/lab`, run `python3 -B wan_proxy.py "$name"` on B and then A for each selected workload. Start each workload only when ready to test it. All labels must be fresh and alphanumeric on both the workstation and A.

## Run a comparison

From the operator workstation, with the same `lab.conf` as the WAN test, define a helper for a fresh workload. Run each invocation separately so a time-budget miss can be distinguished from a failed move.

```sh
run_cutover_trial() {
  ssh -F lab.conf a "cmotion bootstrap $1 a && cmotion health $1 && cmotion check $1 b" &&
    python3 -B tests/live/transport.py lab.conf "$1" "$1" --rate 20 --cutover "$2"
}

run_cutover_trial ledger3 overlap
run_cutover_trial ledger4 exit
run_cutover_trial ledger6 freeze
```

Use the following order for the full intercontinental comparison. Each row is one set of fresh workloads. Run each name once.

| Group | Fixture | First | Second | Third |
|---|---|---|---|---|
| 1 | 512 MiB file | ledger3 overlap | ledger4 exit | ledger6 freeze |
| 4 | 2 GiB file | bulk exit | bulkqueue freeze | bulk3 overlap |
| 6 | 512 MiB SQLite, high entropy | entropy1 freeze | entropy2 overlap | entropy7 exit |
| 5 | 2 GiB file, huge pages | pages1 overlap | pages2 freeze | pages3 exit |
| 2 | 512 MiB SQLite | db1 freeze | db2 exit | db5 overlap |
| 7 | 512 MiB SQLite, high entropy and huge pages | entropy3 exit | entropy4 overlap | entropy8 freeze |
| 3 | 512 MiB SQLite | db3 overlap | db4 freeze | db6 exit |
| 8 | 512 MiB SQLite, high entropy and huge pages | entropy5 freeze | entropy6 exit | entropy9 overlap |

The Sydney-only series ran the exit and serial-freeze pairs first. It added the overlap trials on fresh workloads after building that variant. See the [individual receipts](../../docs/results/2026-12-29-freeze.csv) for the exact order.

For the separate 100 writes/s comparison, keep the same configuration and start the two remaining file ledgers on A, one at a time. Bootstrap and check each as in the helper. Run `python3 -B tests/live/transport.py lab.conf demo rate1 --rate 100 --cutover exit` and then `python3 -B tests/live/transport.py lab.conf ledger2 rate2 --rate 100 --cutover overlap`. Keep these two results separate from the 20 writes/s table.

## Fault injection

Use a separate fresh workload. The lab flag forces an error after the receiver has restored successfully and the source fence has been checked again. Leave the original worker SSH path available even in direct mode. A one-use data receiver cannot be reused for recovery.

```sh
ssh -F lab.conf a 'cmotion bootstrap ledger5 a && cmotion check ledger5 b'
python3 -B tests/live/transport.py lab.conf ledger5 rollback3 --rate 20 \
  --cutover overlap --abort-after-probe ssh
```

Choose `--abort-after-probe direct` for the same test over the one-use data connection. An injected failure is expected to make the inner move command fail. The runner checks the rollback decision, unchanged ownership, original container ID, PID and start timestamp, successful source health check, absent destination container, ledger and client samples. A verified rollback still fails the timing target if any measured interval reaches one second. Keep its result separate from successful moves.

### Reusing healthy workers during an injected abort

For this optional follow-up, apply `patch -d cmotion -p1 < tests/live/freeze-reuse.patch` after the other two patches on both guests before building. Confirm identical worker binaries. With a fresh ledger, compare the reconnect and reuse paths in order. Run the second trial only when the first rollback is complete, the same source is healthy and admission checks pass.

```sh
python3 -B tests/live/transport.py lab.conf ledger5 first --cutover overlap --abort-after-probe direct
python3 -B tests/live/transport.py lab.conf ledger5 second --cutover overlap --abort-after-probe direct \
  --reuse-on-abort --prior-trace first.json.gz
```

Supply one `--prior-trace` for each earlier trial in chronological order, including any client trace from a rejected move. The runner verifies continuity from the first empty ledger. A fresh ledger needs no prior trace. If the proxy is still reporting elevated latency, observe the service with read-only requests and retry admission after it recovers.

Reuse is limited to a deliberate failure at a known point after the final verified reply. The controller rereads the journal, matches the job, phase, owner and endpoints, then invokes the same discard and resume sequence on its open workers. Never infer a clean channel after a timeout, an interrupted response or a failed worker. These trials do not cover a partition.

## Verify and remove the lab

The runner saves a compressed trace, log, final status and summary next to `lab.conf`. A completed move can miss the time target. Check ownership and the trace before classifying a nonzero exit. A failed pre-commit recovery can leave a frozen task and an inaccessible filesystem. Keep ingress closed if the owner is uncertain. Inspect `cmotion status` and use the matching lab build for recovery.

For successful moves, run `python3 -B tests/live/check.py LABEL.json.gz` and compare the device, task and phase records in the log with `sourceStop` in the status. Confirm exactly one running application on the recorded owner. Read `/verify` through A for each service again, one at a time, and match the entire response to the trace's `final` array. Confirm that no one-use ticket, TCP listener or recovery guard remains. Destroy the disposable guests, temporary keys, network rules and storage.
