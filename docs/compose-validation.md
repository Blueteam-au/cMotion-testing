# Five-service Compose validation, 28 December 2026 UTC

The [15 completed large migrations](results/2026-12-28-compose.csv) covered **42,846 acknowledged writes** with maximum gaps of **0.972–2.588 seconds**. All 15 met the 5-second client budget with no failed requests or retries. This series spans multiple revisions and two write profiles. The [controller interruption trials](#controller-interruption-at-66-gib), [capacity refusals](#staging-limits-under-frequent-writes) and [earlier failures](#failures-and-limits) are reported separately.

## Workload

Two x86-64 EC2 r7i.8xlarge guests in us-east-1a each had 32 vCPUs, 256 GiB RAM, a 640 GiB encrypted gp3 root volume with 14,000 IOPS and 1,000 MiB/s provisioned throughput, and 152 GiB of private tmpfs capacity. The guests used NixOS 26.11, kernel 6.18.70, Docker 29.10.1, runc 1.5.3 and CRIU 4.3.1. The controller and lab-only HAProxy ran on A. A client on B used A's private endpoint in both directions. The [lab procedure](../tests/live/compose.md) describes the test.

| Service | Anonymous payload | Named volume | Host bind |
| --- | ---: | --- | --- |
| api | Control state | | |
| alpha | 16 GiB | records | |
| bravo | 16 GiB | | store |
| charlie | 16 GiB | events | archive |
| delta | 16 GiB | index | |

Each of five 64 GiB sparse ext4 disks held a 16 GiB random file plus an open ledger. The application touched every MiB of its 64 GiB RAM payload with random data. The worker memory limit also covered Python, an extra 16 MiB mutable ring and file cache. Disk capacity was 320 GiB, while the five random files totaled 80 GiB. Baseline bytes also include filesystem metadata, journals and other allocated blocks.

Every client POST went through the API to all four workers by Docker service name. One acknowledgement covered a 64 KiB change to **each** worker's RAM ring and one 4 KiB record with `fsync` on **each** of five ledgers. The client used a fresh connection and waited 10 ms after each response. It issued one request at a time with no retries. The checker validated process identities, sequences and file offsets on every response. It compared full application memory and file SHA-256 digests, reconstructed the ring contents, checked anonymous resident memory, inspected mount types and backing filesystems, independently hashed files through the host mounts and verified every ledger record in order.

The **maximum gap** is measured on the client between completed writes across the whole run, including pre-copy. It includes the 10 ms wait. The controller's `holdToReady` ends before traffic activation. Wall time covers the migration job including live copy and cleanup. The independent data audit runs outside those timings. See the [per-run measurements](results/2026-12-28-compose.csv) for payload and elapsed transfer times, controller phases, request latency and client gaps.

## Comparing disk verification

In the first matched series, both modes ran in both directions with the same deployment. The order was stream, readback, readback, stream. The [readback policy](https://github.com/Blueteam-au/cMotion/blob/main/docs/compose.md#disk-verification) rechecked 87.65 and 88.54 GiB of staged data on the first pass. The slowest service spent 23.66 and 22.29 seconds rereading, including its serial mounts. Final rereads cost 3 and 2 ms. The per-service work can overlap other operations, and cached reads are possible.

| Direction | Verification | Disk baseline | Whole job | Max gap | Writes |
| --- | --- | ---: | ---: | ---: | ---: |
| B to A | stream | 170.19 s | 241.55 s | 1,909 ms | 3,502 |
| A to B | readback | 325.76 s | 400.55 s | 2,357 ms | 6,348 |
| B to A | readback | 224.64 s | 292.08 s | 2,588 ms | 4,082 |
| A to B | stream | 183.85 s | 250.54 s | 2,354 ms | 4,103 |

Storage throughput and cache state varied. For example, two readback runs differed by 108 seconds in whole-job duration. The direct reread measurements are more useful than attributing the entire wall-time difference to the policy. Default to readback for the independent write check. Use `--disk-verification stream` when eliminating the extra I/O is worth trusting synchronized writes. The transfer checksums, manifest, ownership and readiness checks remain enabled.

## Optimized runs

The second deployment started fresh. Changes included grouped manifests, double-buffered sequential scans, an earlier cgroup freezer check and preparation of the target device mappings before the traffic hold. Starting with the second row, the receiver also verified each block in a reusable buffer before writing. The controller used a 100 ms delta target, a 4,500 ms admission limit and a 2,200 ms overhead reserve. Both hosts used local paging, dm-era tracking, five restore slots and the stopped receiver barrier.

| Direction | Verification | Live delta estimates, ms | Whole job | Hold to ready | Max gap | Writes |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| A to B | readback | 139169 → 576 → 24 | 232.15 s | 1,577 ms | 1,644 ms | 3,656 |
| B to A | readback | 150287 → 557 → 18 | 220.26 s | 1,865 ms | 1,922 ms | 3,163 |
| A to B | stream | 153563 → 714 → 13 | 217.93 s | 1,482 ms | 1,554 ms | 3,571 |
| B to A | stream | 146869 → 590 → 19 | 201.17 s | 1,873 ms | 1,948 ms | 2,881 |
| A to B | readback | 156821 → 621 → 20 | 240.20 s | 1,504 ms | 1,580 ms | 3,942 |

Across these five optimized moves, the external client received **17,213 acknowledgements with zero errors**. The four matched runs on the final buffer implementation had the following averages.

| Policy | Baseline readback on slowest service | Whole job | Client gap |
| --- | ---: | ---: | ---: |
| readback | 14.27 s | 230.23 s | 1,750.9 ms |
| stream | 0 s | 209.55 s | 1,750.7 ms |

The stream runs finished about 21 seconds earlier on average. Their gap was about 26 ms shorter in one direction and 26 ms longer in the other. With only one observation per direction and mode, there is no evidence here for a consistent cutover gain from disabling the second read.

For a separate receiver-only comparison, `python3 -B tools/cmotion.py test -run '^$' -bench '^BenchmarkDiskStream$' -benchtime=6x -count=5 -benchmem` replays the same 32 MiB wire data against a warm local file. On an Apple M1 Pro the median over five batches was 50.84 ms per receive with readback (8.00 ms inside the reread) and 40.72 ms with stream. This isolates the local cost of the option. It excludes network, CRIU and the stopped path.

The first optimized move began with the full source audit. Subsequent runs reused the immediately preceding verified destination as their source reference. The offline report also matched the complete snapshot and generation across every consecutive pair within each deployment. The first live delta in the table includes the baseline. The estimate accounts for the slowest service. Full transfer time, including disk scans and synchronization, is separately accounted for in the [admission decision](https://github.com/Blueteam-au/cMotion/blob/main/docs/design.md#convergence).

In the first optimized run the four large CRIU dumps finished in 258–261 ms. The workers exited about 810–833 ms after the final image directories appeared. The last source mount disappeared at about 882 ms. The entire stop step took 913 ms. The final disk transfer including verification took 221 ms, the final memory transfer and mounting took 57 ms, and Docker restore took 224 ms. Verification rereads contributed 2 ms to the final pass. Checking the source exit was material to downtime and protects against concurrent writers.

## Staging limits under frequent writes

The high-write project retained the four 16 GiB random RAM regions and added a 512 MiB ring per worker, for **66 GiB** of application data. It used five 1 GiB random files on five 8 GiB disks. Each acknowledged operation changed 8 MiB of RAM and synchronously appended 320 KiB to the five ledgers.

Originally each worker allocated a 2 MiB temporary for each ring update. The first RAM delta was 70,878,048,583 bytes, almost the size of the baseline. In an isolated 1 GiB test, 1,024 of 1,024 sampled pages of an untouched mapping acquired the soft-dirty flag in three trials. Performing the same writes in 64 KiB slices reduced the count to zero in all three repeats. This is consistent with [Linux marking new and expanded memory mappings dirty](https://docs.kernel.org/admin-guide/mm/soft-dirty.html). The fixture now uses bounded slices. Qualify the actual allocator and dirty footprint of applications before choosing a budget.

With the original workload, sending that unusable delta took **46.17 seconds**. The staging filesystem then had 20,228 MiB free against a required final reserve of 74,496 MiB. cMotion now checks the reserve immediately after each live pre-dump. The repeat refused after the baseline and first incremental pre-dump, before a second memory transfer. Neither run held traffic. Both source audits passed, with 1,850 and 1,290 acknowledged writes and maximum gaps of 462 and 354 ms respectively.

Both moves with bounded allocations used default disk readback. The maximum client gap occurred at cutover. There were no request failures or retries. The checker verified the original process identities, every byte of the stable data, the mutated rings and the complete sequence of 2,451 writes across the two moves.

| Direction | Live RAM transfers, decimal MB | Delta estimates, ms | Final RAM, MB | Stop | Hold to ready | Max gap | Writes |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| A to B | 70,932 → 2,156 → 279 → 67 | 61,456 → 2,337 → 242 → 58 | 110 | 1,056 ms | 1,708 ms | 1,825 ms | 1,380 |
| B to A | 70,932 → 2,156 → 205 → 46 | 52,804 → 1,853 → 161 → 39 | 57 | 841 ms | 1,422 ms | 1,498 ms | 1,071 |

The transfer estimate governs admission. Writes continue through the last pre-dump and readiness checks, so the final payload can grow. On the first move, the live round estimated at 58 ms took 217 ms including scan and synchronization work. The controller used the larger value plus margin in its pause estimate.

## Transparent huge pages

The `huge` deployment used the same 66 GiB workload and readback policy. Each worker opted its stable 16 GiB region into [transparent huge pages](https://docs.kernel.org/admin-guide/mm/transhuge.html). The kernel was in `madvise` mode. The first migration began with the full 64 GiB backed by huge pages. The immediate post-restore audit found zero anonymous huge pages, even though those regions retained the advice flag. The second move used the restored backing as-is.

The [lab helper](../tests/live/stack_huge.py) requests promotion of the same resident allocations before subsequent moves. It uses 32 MiB windows on each worker under client writes. The preparation column measures the helper, outside the controller's job time. The client gap includes preparation. Both the original and promoted deployments kept all verification enabled.

| Direction | Huge pages at pre-copy | Preparation | Stop | Hold to ready | Max gap | Writes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A to B | 64 GiB | At startup | 289 ms | 971 ms | 1,067 ms | 1,384 |
| B to A | 0 GiB | None | 868 ms | 1,491 ms | 1,537 ms | 1,095 |
| A to B | 64 GiB | 7.03 s | 263 ms | 913 ms | 1,023 ms | 1,446 |
| B to A | 64 GiB | 7.69 s | 307 ms | 894 ms | 972 ms | 1,222 |

On the two B-to-A runs, preparation cut the observed stop time by 561 ms and the client gap by 565 ms. This is one comparison in that direction. The cost of promotion is additional live work that may increase latency or fail under memory pressure. Both prepared transfers started with 64 GiB of huge pages and finished with zero. Promotion remains a lab experiment for explicitly opted-in allocations.

## Recovery and refusal

The smaller `pocket` project used the same topology with four 128 MiB payloads and five 64 MiB files. The following tests included application memory and storage verification.

| Case | Result | Maximum gap | Writes |
| --- | --- | ---: | ---: |
| Normal move | All five services switched together | 677 ms | 110 |
| Kill controller after observing all five target tasks stopped | Discarded the receivers and resumed the original generation | 3,371 ms | 96 |
| Set a 1 ms transfer target | Refused at 14 ms with ingress still on the source | 177 ms | 110 |
| Drop the acknowledgement after HAProxy activated the target | Observed three new writes on the committed owner before recovery and verified all of them after recovery | 669 ms | 124 |
| Repeat the controller kill with local paging on rollback | Original owner resumed, no route change | 3,433 ms | 113 |
| Kill controller, then lose rollback activation acknowledgement | Verified three additional writes during uncertain activation and the full original generation | 3,337 ms | 123 |

### Controller interruption at 66 GiB

With the original eager rollback, the test observed all five target processes in Linux stopped state `T` and killed the controller before resumption. The time from holding traffic to recording `reverting` was 12.31 seconds. The proxy exhausted its hold and one request received HTTP 503. A separate source audit verified all 1,166 acknowledged operations in this run. The failed operation had no effect. This failed trial is excluded from the successful timings.

The revised implementation removes the target containers, page handlers and candidate disks before resuming any source. It can now restore the original five processes using local paging and reclaim inactive target RAM images after activation. The live recovery test uses an automated witness and invokes `recover` immediately. Real failure detection, operator response and host outages can extend the gap.

| Case | Max gap | Acknowledged writes | Result |
| --- | ---: | ---: | --- |
| Kill the controller after observing all five receivers stopped | 4,476 ms | 1,512 | Source resumed with the same process identities, all data verified and no route changes |
| Repeat the interruption and lose the source activation acknowledgement | 4,580 ms | 1,392 | Verified three writes accepted during the uncertain response and all 6,521 operations since bootstrap |

## Failures and limits

The initial large startup exceeded the original 512 MiB of per-worker memory headroom while seeding files. After recovering that deployment, the fixture was changed to allow 2 GiB of headroom and synchronize each 64 MiB of generated data. Fresh startup with the normal host writeback settings then succeeded in 161 seconds.

An early migration produced an HTTP 502 after switching to B. An interrupted small move also exposed a partially applied, unacknowledged fan-out operation. Docker's new embedded DNS listener had a different port, while the checkpoint carried old connection-tracking records. The revised implementation excludes old flow images on restore and rollback, and the current audit checks for stale resolver mappings. The early failed trials are excluded from the successful timing series. Application-level atomicity still requires application support.

These are synthetic workloads on a same-zone pair, with a large, mostly stable working set and a limited rate of dirtying. The timings do not establish a general downtime bound for high-churn writers, arbitrary Compose projects, established backend TCP sessions, host loss or different storage. Qualify the actual stack, ingress and recovery procedure before production use.
