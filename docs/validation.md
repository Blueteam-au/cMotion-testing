# EC2 validation, 28 December 2026 UTC

For the five-service project with 64 GiB of application memory, Docker named volumes and host binds, see [Compose validation](compose-validation.md).

The stopped-restore series completed 24 two-host moves and 38,816 client requests without an error or retry. The longest observed interval between completed requests was **887 ms**. The slowest individual request took **854 ms**. These are observed maxima for the workloads below. A separate earlier series exceeded one second during pre-copy, and a failed restore took longer to roll back.

## Test conditions

- Two x86-64 EC2 guests in one availability zone, us-east-1a. Each had a 24 GiB encrypted gp3 root volume. The main tests used m6i.xlarge with 4 vCPUs and 16 GiB RAM. Earlier tests used c6i.xlarge with 4 vCPUs and 8 GiB.
- NixOS 26.11, kernel 6.18.70, Docker 29.10.1, containerd 2.4.1, runc 1.5.3 and CRIU 4.3.1 with the [local paging patch](../nix/criu-lazy-parents.patch). The pinned module used `lazyRestore = true`, `volumeTracking = "era"` and 4,608 MiB private tmpfs on each node. Both acceleration options are opt-in.
- The controller and test-only HAProxy ran on A. B ran the external HTTP client through A's private frontend, including when the service itself ran on B. Each series alternated directions eight times, four each way. No user traffic passed through a public service. Neither cross-zone latency nor an independent third client host was tested.
- Each write used a new HTTP connection. Pings used one persistent downstream connection with a 50 ms wait after each reply. HAProxy closed its upstream connection after each request. The client made no retries. This tests a surviving proxy connection and a clean backend drain. It does not demonstrate moving established TCP connections into a different kernel.
- Every application kept a random identity, a random RAM allocation and a mutable 8 MiB ring. Each write changed 64 KiB of the ring and appended a 4 KiB record derived from the previous state and operation path. The test checked sequence, state, file position and every observed ping. Full snapshots compared random memory, ring, disk payload and the complete ordered ledger. SQLite also ran `PRAGMA integrity_check`.
- The file service kept a ledger open, called `fsync` for every record and used a 512 MiB ext4 image with a 64 MiB random file. SQLite kept one connection open with DELETE journaling and FULL synchronization on a 1 GiB ext4 image. The larger file service used a 4 GiB ext4 image containing a 1 GiB random file and its growing ledger. Filesystem capacity and bytes transferred differ.

## Stopped target, immediate continuation

The admission settings were `targetDeltaMs = 35`, `maxPauseMs = 1000`, `overheadMs = 700` and `stageStopped = true`. The controller verified Linux state `T` and source fencing, then immediately signalled the target. The initial disk pass ran unrestricted. Each row covers eight moves. Time columns are milliseconds, rounded to the nearest millisecond.

| Service | RAM | Writes/s | Writes | Pings | Hold to ready | Largest write gap | Largest ping gap | Slowest request |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Open file | 1 GiB | 100 | 7,535 | 1,283 | 439–587 | 542 | 682 | 723 |
| SQLite | 1 GiB | 40 | 3,029 | 1,196 | 457–668 | 597 | 800 | 854 |
| Large open file | 2 GiB | 100 | 21,864 | 3,909 | 581–700 | 666 | 887 | 850 |

[Per-move receipts and series maxima](results/2026-12-28.csv) include the measured pre-copy history. The first large move went from a 7,414 ms baseline to 132 ms and then 9 ms of estimated delta transfer. The controller also counted full transfer and verification time in the pause estimate. It spent 19–24 ms on the extra fence, receiver inspection and continue request across the series, with a median of 20 ms. That figure excludes the later readiness probe.

`hold_to_ready_ms` runs from asking ingress to hold through successful target health verification. The durable decision and activation still follow. `client_write_gap_ms` and `client_ping_gap_ms` measure the last completion on one backend to the first completion on the other. `series_*` values cover the entire client trace, including pre-copy, and repeat for each move in that series. Do not sum repeated totals. A gap includes ordinary processing and client scheduling. One request's latency may include additional queuing. Client clocks are monotonic and local to the load generator.

## Separating restore from switchover

- A direct CRIU test with three pre-dumps restored a 2 GiB process to a stopped state in 15.5 ms. A 2,304 MiB process with six parents took 15.6 ms. After resume the test hashed every byte and checked the mutable ring. These figures exclude Docker, the checkpoint, storage, routing and subsequent page loading.
- A separate single-host Docker checkpoint with a private network holder and the runc annotation restored in a stopped state. Its counter stayed at 12 for a second and resumed at 13 with the same identity and 64 MiB memory hash. Docker's custom checkpoint directory failed on this stack. The probe used Docker's default storage. The migration worker uses its named runtime.
- In the two-host [witness test](../tests/live/README.md#observe-the-stopped-receiver), the controller intentionally waited after restoring a 1 GiB service. The restore call took 112 ms. The receiver stayed in state `T` for 21 samples over 1.003 s and showed 1,067,892 KiB resident memory. The local handler completed while it was stopped. After the controller resumed it, process state, cursor, RAM and disk matched. The deliberate wait increased hold-to-ready time to 2,289 ms. This run is excluded from the automatic timing series.
- Repeating the witness with the 2 GiB service showed the receiver's resident memory growing from 1,377,776 to 2,116,472 KiB while all 21 samples over 1.004 s reported `T`. The local handler finished before the controller resumed the process. The restore call took 126 ms, and the deliberate observation raised hold-to-ready time to 2,210 ms. The same process identity, RAM, sequence and persistent data were verified after resuming.

## Comparison and limits

[Immediate restore on 16 GiB hosts](results/2026-12-28-immediate.csv) also completed 24 moves, 37,426 requests and zero errors. The 1 GiB file and SQLite series had maximum completion gaps of 637 and 749 ms. The large service's longest backend transition took 715 ms, but a request during the first disk copy took **1,284 ms** and the largest ping interval reached **1,197 ms**. This series missed the one-second whole-run objective. It used the earlier default admission policy for the large workload. The timings alone cannot isolate the effect of stopped restore because the storage cache state, accumulated data, admission settings and revisions varied.

[Earlier 8 GiB measurements](results/2026-12-28-8g.csv) covered 16 accelerated moves with the smaller workloads. All 12,683 requests succeeded. Ordinary eager restore and full-disk scans had previously produced a 2,785 ms maximum gap at 40 SQLite writes/s. At 60 SQLite writes/s one earlier run exceeded five seconds. A no-migration sample at that rate already had a 1.65 s worst request. A later attempt refused cutover with a backlogged source even though the last delta took 7 ms. Qualify actual application headroom separately from the transfer target.

These are synthetic single-writer tests on trusted, matching machines. They do not qualify arbitrary images, databases with multiple writers, direct backend sockets, host failure during ongoing writes, independent scheduled jobs or a production routing integration. Use the [operator guide](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md) and [reproduction instructions](../tests/live/README.md) before a pilot.

## Baseline I/O

The largest disk was tested again with `baselineDiskMiBps = 80`. For each cold run B had rebooted before starting the workload. Both began on B at 100 writes/s. [The fixed client window](results/2026-12-28-baseline.csv) compares all 1,800 writes issued from second 2 inclusive to second 20 exclusive in each trace. Percentiles use nearest rank. Both windows precede the first memory pre-dump.

| Initial disk limit | Disk payload | Disk pass | Write p50 | Write p99 | Slowest write |
| --- | ---: | ---: | ---: | ---: | ---: |
| Unrestricted | 1,299,185,664 bytes | 21.46 s | 7.83 ms | 128.81 ms | 142.88 ms |
| 80 MiB/s | 1,391,656,960 bytes | 29.97 s | 9.31 ms | 10.71 ms | 16.51 ms |

The [two paced moves](results/2026-12-28-paced.csv) completed 9,655 requests with zero errors. The worst client gap was 847 ms and the worst request took 844 ms. Replay of all six large-service traces, including three earlier failed series, verified the final ledger through 66,583 records. The second run had a larger ledger. These observations show a tradeoff between baseline duration and foreground latency. They do not establish that a particular rate will prevent every stall. Leave the cap off unless measurements on the intended storage justify one.

## Failure and maintenance drills

The following drills are separate from the 24 timed stopped-target moves. A rollback, refusal or manual recovery is never counted as a successful migration.

| Drill | Observed outcome |
| --- | --- |
| Require a 1 ms live delta | The final build measured 2,938 → 65 → 10 → 9 → 9 → 9 → 9 ms and cancelled for lack of progress. Ingress was never held. All 1,578 client requests succeeded. |
| Insufficient free RAM | A 2 GiB workload could not reliably fit the full worst-case reserve on the 8 GiB pair. Admission cancelled before the hold. The larger tests used 16 GiB without weakening the reserve. |
| First 2 GiB lazy restore | The earlier handler failed on a contiguous 2 GiB memory range. Rollback preserved the original process and all 2,497 writes. The slowest request took 5.15 s, exceeding the original five-second goal during failure recovery. The pinned patch now uses a machine-word length and bounds the read buffer. The larger probes and live series above passed after the change. |
| Missing receiver, dropped hold acknowledgement, controller death before commit | An unconfirmed receiver blocked unsafe activation. Once fenced, the source could resume. Killing the controller in `staged` left a stopped target. Recovery discarded it, restored the source's original RAM and disk, matched 58,254 records and released both reservations. |
| Dropped activation acknowledgement | The committed target remained authoritative. A new operation was refused until `recover` reconciled the decision. The local page handler survived the lost connection. |
| Lost checkpoint on source reboot | Warm recovery refused to invent a new process. A wrong transaction ID failed. Explicit cold recovery preserved persistent records with a new in-memory identity. |
| Kill controller in `cleaning`, acknowledge more writes on B, reboot B | Warm recovery blocked with B still authoritative. Explicit cold recovery recovered all 18,622 SQLite records, including the 183 written after commitment. Exactly one application remained running. |
| Application update and cancellation | The original lab verifier exhausted its memory limit by reading whole files. An offline filesystem and hash check matched all 43,379 records. The stopped update rejected a volume size change, retained the exact disk and switched to a streaming verifier. A later command deliberately exited before readiness. A stale cancellation ID failed. Cancelling the exact start and restoring the prior command preserved 58,254 records. |
| Offline backup | Checked a copy of an unmounted image with `e2fsck -fn`. Extracted the SQLite file and checked integrity and ordered records independently of the running service. |

A test result only covers the combinations exercised. In particular, the lab's arbitrary stop and reboot drills do not measure an automatic failover service objective. The proxy remained external to the migrating application.
