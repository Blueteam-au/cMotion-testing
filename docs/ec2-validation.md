# Live migration on two 32 GiB EC2 hosts, 28–29 December 2026 UTC

**All 91,315 acknowledged writes matched the saved state and ledgers.** Across 161 migration attempts, 124 committed and 37 rolled back. The suite intentionally triggered controller crashes, lost replies, insufficient space and convergence limits. One overload trial returned HTTP 503 and exceeded the five-second client budget.

| Build | Attempts | Committed | Rolled back | Verified writes |
| --- | ---: | ---: | ---: | ---: |
| Previous commit | 20 | 20 | 0 | 3,966 |
| Initial protocol 4 | 43 | 31 | 12 | 22,003 |
| After huge-page retry fix | 11 | 4 | 7 | 14,486 |
| Final build, Compose | 65 | 49 | 16 | 28,463 |
| Final build, single container | 22 | 20 | 2 | 22,397 |

- [Huge-page preparation](#combined-result) shortened the maximum write gap by a median 43 ms in 18 successful matched pairs. It also caused five allocation refusals. Keep it opt-in.
- [Default behavior](#default-behavior-against-the-previous-commit) showed little change in the median client gap. Pooled p99 request latency increased. The tests do not support a general performance claim.
- [Automatic recovery](#recovery-under-writes) followed the durable decision across 23 guarded fault tests. A second lost reply during rollback still required an explicit recovery command.
- [Overload](#overload-and-recovery) exposed a client error at 200 writes/s. At 100 writes/s the same service subsequently completed six more moves. Qualify the actual service and its proxy under load before choosing a production limit.

## Reading the evidence

The [Compose trial log](results/2026-12-29-ec2-compose.csv) includes unsuccessful attempts in execution order. The `scenario` column records what happened, `phase` records the durable outcome and `checker_exit` records the original test exit code. A zero exit on an intentional refusal means the refusal and all data checks were verified. A nonzero exit stays in the log even if an independent audit later confirmed integrity. The `separate_audit` flag identifies the three attempts that needed that procedure. `decision` is the last pre-copy decision. A subsequent readiness check can still reject a proposed cutover.

The log distinguishes the initial protocol 4 build (`v4-initial`), the huge-page retry and accounting fix (`v4-retry`), and the subsequent pacing correction (`v4-final`). The comparison build is Git revision `19be729` on protocol 3. Each upgrade occurred with no active transaction. The controller and worker ran the same build, and the checks compared source hashes on both hosts. The CSV omits account, host, container and transaction identifiers.

## Test conditions

Two On-Demand `m7i.2xlarge` instances in the same `us-east-1a` subnet ran the controller and test HAProxy on A and the client on B. Each had eight vCPUs, 32 GiB of RAM, 24 GiB of private tmpfs capacity and one encrypted 128 GiB gp3 disk at baseline performance. Traffic used the private addresses. Only the pair could reach the workload ports. The test used synthetic data.

AWS recorded launch at 22:58:07 UTC on 28 December and termination initiation at 00:58:08 UTC on 29 December. The two hours included setup, builds, checks and fault injection. All three remaining active services were healthy at the final check. There was no active transaction or worker reservation. The Compose workload used the compact 6 GiB high-write profile in place of the [earlier 66 GiB workload](compose-validation.md). After shutdown, a second AWS query confirmed both instances terminated and no tagged volumes, interfaces, security groups or key pairs remained. The temporary local SSH key and control sockets were removed.

The AWS Price List API returned [On-Demand Linux](https://aws.amazon.com/ec2/pricing/on-demand/) at $0.4032 per instance-hour, [gp3](https://aws.amazon.com/ebs/pricing/) at $0.08 per GB-month and [in-use public IPv4](https://aws.amazon.com/vpc/pricing/) at $0.005 per address-hour. The two-hour estimate is **US$1.69** for both hosts combined, including $1.61 compute, about $0.06 storage and $0.02 IPv4. It excludes transfer charges, taxes, account credits and any billing adjustments.

Both hosts built the same Go sources against the repository's locked NixOS 26.11 package set. The stack used Linux 6.18.70, Docker 29.10.1, runc 1.5.3, CRIU 4.3.1 with the local paging patch, HAProxy 3.5.1, dm-era tracking and five restore slots. Disk readback and the stopped receiver barrier stayed enabled. Linux transparent huge pages were in `madvise` mode.

The [Compose procedure](../tests/live/compose.md#combined-migration-policy) describes the setup. To reproduce the two principal projects, render both hosts with these options.

```sh
python3 -B tests/live/stack_config.py "$NODE" "$A" "$B" --compact \
  --prepare-huge --auto-recover --forecast-lead-ms 75 --pace-delay-ms 10
```

| Project | Per worker, stable + writable RAM | Per mount, initial file / disk | Per acknowledged write, whole project |
| --- | --- | --- | --- |
| `pocket` | 128 + 16 MiB | 64 MiB / 2 GiB | 256 KiB changed in RAM and 20 KiB appended |
| `huge` | 1,024 + 512 MiB | 256 MiB / 8 GiB | 8 MiB changed in RAM and 320 KiB appended |

Each project ran a diskless API and four workers with three named volumes and two bind mounts. The client issued one write at a time with 10 ms between responses and the next request. Every operation updated all four workers and synced all five ledgers. The checker compared process tokens, sequence numbers, file offsets, memory and file hashes, reconstructed the writable rings, inspected the Docker routes and mounts, and independently read back every ledger entry. It also checked the new DNS mapping. Verification ran outside the timed migration.

The **client gap** is the largest interval between completed writes anywhere in one trace, including pre-copy. The five-second limit applies to both that gap and the slowest request. **Hold to ready** measures from closing ingress to a healthy destination, before activation. **Whole job** includes controller preparation and cleanup. The transfer target was 100 ms, the overhead allowance 2,200 ms and the admission limit 4,500 ms unless specified otherwise.

## Comparing huge-page preparation

The comparison kept the same `huge` deployment, write pattern, ingress, guard, forecasting and readback settings. The control removed the `hugePageMiB` selection, equivalent to rendering with `--huge-pages` in place of `--prepare-huge`. Both variants requested huge pages at allocation. Only one promoted the selected stable regions again before moving. Each pair compares the same direction in adjacent round trips, alternating the order of the two settings. Paired differences can differ from the difference between the two group medians.

The first round trip established the initial and restored backing. Trial `h07` was refused before ingress closed. Readiness took 626 ms and raised the projected transfer from 99 to 102 ms. A stayed active and all 493 writes survived. The checker originally stopped when it found the source still owned the project. A separate full audit on the unchanged deployment passed before retrying. The checker now captures that audit before reporting an unexpected rollback. The retry began with 4 GiB already promoted, so that round trip is included in the attempt log and excluded from the matched comparison.

The first deployment yielded five complete pairs in each direction, from trials `h03–h06` and `h09–h24`. In each consecutive block of four moves, compare the first with the third and the second with the fourth. All 20 started with zero measured anonymous huge pages. The prepared cases reached 4 GiB, and the post-restore checks again measured zero. The table gives medians across runs. Each run contributes its own request p99.

| Source | Preparation | Prepare | Stop | Hold to ready | Client gap | Request p99 | Whole job |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | Off | — | 220 ms | 740 ms | 789 ms | 60.2 ms | 40.62 s |
| A | On | 445 ms | 178 ms | 699 ms | 742 ms | 59.9 ms | 45.59 s |
| B | Off | — | 220 ms | 729 ms | 810 ms | 66.1 ms | 43.14 s |
| B | On | 438 ms | 172 ms | 688 ms | 724 ms | 66.7 ms | 47.69 s |

Source stop and hold to ready were shorter in all ten pairs. The maximum write gap was shorter in nine. Median paired changes were **−46 ms for stop, −23 ms for hold to ready and −46 ms for the write gap**. Median request p99 changed by +0.13 ms. The worst gap was 847 ms without preparation and 780 ms with it. Only four of ten prepared jobs finished sooner. The median paired whole-job difference was +2.89 seconds. Ledger growth, disk traffic and direction affect total time. The measured promotion step itself took a median 442 ms while ingress stayed open.

### Where the optimization failed

- In `h25`, the measured delta was 42 ms. Readiness took 627 ms, and the new forecast reached 107 ms. The admission check left traffic on A. The 1,234 writes and all data checks passed.
- In `h26`, Linux returned `ENOMEM` on all four workers. The application cgroups recorded no OOM kills. The host reported more than 22 GiB available, but no free order-9 or order-10 blocks in its normal zone at inspection. The first implementation recorded zero after an unsuccessful call. An independent check found 3,950,592 KiB of anonymous huge pages. The next transaction confirmed that number before further promotion.
- The revised worker remeasures the original region on error and [bounds retries](https://github.com/Blueteam-au/cMotion/blob/main/docs/design.md#preparing-and-stopping-the-source). On the first fresh attempt after the change, all four workers exhausted both retries. The receipt summed to 1,216,512 KiB, exactly matching the independent process check. All 72 writes passed and traffic stayed on A.
- In a separate diagnostic, Linux released approximately 6.1 GiB of clean cache for the five unmounted `previous.raw` files. The files stayed in place and the system cache was never flushed globally. The next attempt still failed, with 1,247,232 KiB measured by both checks. cMotion makes no such cache change. With preparation disabled on the same application, the round trip completed with 1,386 and 1,325 verified writes and maximum gaps of 895 and 822 ms.

Keep promotion opt-in. Total available memory alone cannot establish that a specific mapping will be backed by huge pages. A failed promotion leaves the live application on its source. Verify the receipt and health before deciding whether to retry without preparation.

### Independent deployment

After both fixes, `churn2` used separate disks on the same hosts. It repeated the `huge` sizes, write pattern and policy. All four workers set `HUGE_RAM=1`. The prepared variant selected 1,024 MiB per worker in `hugePageMiB`. A round trip established zero huge-page backing after restore. Subsequent blocks alternated the order of the prepared and unprepared round trips. A pair requires the same direction, a completed move with each setting and zero initial backing on both moves.

- `fresh05` reached 110 ms after readiness and was refused. All 434 writes passed. Its retry started with zero backing and is the control for `fresh03`.
- `fresh10` exhausted two allocation retries per worker on B. The corrected receipt and independent check both measured 657,408 KiB. The next attempt reached 4 GiB and all 590 writes passed. Its starting state disqualifies that direction from the timing comparison.
- `fresh19` reached 120 ms after a 629 ms readiness check. A served all 919 writes and retained 4 GiB of promoted pages. Its retry therefore also started outside the comparison criteria.
- The revised worker completed `fresh09` and `fresh17` after one automatic retry each, and `fresh20` after eight across four workers. None required restarting the transaction.
- `fresh25` failed allocation on A before the first pre-copy. All 74 writes passed, and both checks measured 96,256 KiB. The final block had no matching prepared moves.

### Combined result

The second deployment added eight eligible pairs. In each block starting at `fresh03`, `07`, `11`, `15` and `19`, compare the first and third moves, then the second and fourth. Use the completed retry for `05` and omit the pairs involving partially or fully promoted retries `10` and `19`. This gives **nine pairs per direction** across the two deployments. The control ran first in nine pairs. Each project contributes the same number of moves from A and B.

| Measurement | Median without preparation | Median with preparation | Median paired change | Prepared value lower |
| --- | ---: | ---: | ---: | ---: |
| Source stop | 224.5 ms | 181.5 ms | −45 ms | 18 / 18 |
| Hold to ready | 740.5 ms | 695 ms | −27.5 ms | 17 / 18 |
| Maximum write gap | 790.8 ms | 740.9 ms | −43.2 ms | 16 / 18 |
| Request p99 | 66.34 ms | 66.12 ms | −0.36 ms | 10 / 18 |
| Whole job | 42.51 s | 42.12 s | −0.30 s | 9 / 18 |

The worst gap in these pairs was 850 ms without preparation and 795 ms with it. Preparation itself took a median 443 ms while the source was serving writes. The median paired gap reduction was 23 ms from A and 67 ms from B. The results support a shorter stop on these hosts. Whole-job time varied with ledger growth and direction. Of 36 total attempts requesting promotion, 28 committed, five were refused during allocation and three were refused by the forecast. The table describes successful matched moves only.

## Forecast accuracy

An intentionally excessive 15,000 ms forecast lead on `pocket` drove a 23 ms measured delta to a 3,394 ms projection. The controller refused to cut over. The client completed 197 writes with a maximum gap of 162 ms. A separate 1 ms delta target also stopped before ingress hold.

Across 52 ordinary committed moves with the 6 GiB projects and a 75 ms lead, absolute errors summed over the final RAM transfers were 20.1% of actual bytes. The corresponding disk figure was 23.8%. The forecast underestimated RAM in 16 moves and disk in 50. All 52 measured hold-to-ready times were below the projected pause, which includes a 2,200 ms overhead allowance. This is a budget check with considerable headroom. The byte estimates are too approximate to replace measured limits. Keep enforcement opt-in and evaluate it with the real application's drain and readiness times.

## Recovery under writes

The guard ran on A. Killing the foreground CLI exercised a controller process crash with both machines still reachable. Each phase test waited for the matching durable decision and checked client routing, owner generation, process tokens, RAM, files and ledgers. Pre-commit kills returned to the source without a client route switch. Once ownership had committed, the client switched once to the destination.

| Injected fault on `pocket` | Final route | Largest write gap | Writes checked |
| --- | --- | ---: | ---: |
| Kill during preparation | Source | 299 ms | 130 |
| Kill during hold, two attempts | Source | 159 ms | 406 |
| Kill while stopping | Source | 3,130 ms | 156 |
| Kill after stopping | Source | 1,811 ms | 171 |
| Kill during restore | Source | 2,190 ms | 142 |
| Kill after observing all five receivers stopped | Source | 2,762 ms | 131 |
| Kill during commit | Destination | 898 ms | 160 |
| Kill during cleanup | Destination | 563 ms | 179 |
| Lose the activation reply after commit | Destination | 564 ms | 160 |
| Kill at staging, then lose the source activation reply | Source | 2,768 ms | 139 |

The first hold test produced a diagnostic from a child process that outlived the CLI. The checker expected every stderr line to be JSON. A separate audit confirmed all 114 acknowledgements before proceeding. After updating the checker to retain diagnostics separately from phase events, the repeat verified 292 more writes.

The lost commit reply test witnessed four successful writes on the destination before the guard reconciled ownership. In the double fault, the guard itself lost the source activation reply. The test observed three writes on the reactivated source and explicitly retried recovery. This is a limit of one-shot automatic recovery. In both cases, replay preserved the writes accepted during uncertainty. A separate preflight with a second process in the API container was rejected without starting a new transaction. Preflight passed again after the process exited.

For `huge`, the first staged fault attempt (`h29`) never reached staging. With a 624 ms readiness check, the projection reached 113 ms against the 100 ms target. The source served all 1,500 verified writes and the largest gap was 175 ms. The fault harness now preserves the audit before reporting that it missed a requested fault. For the two subsequent fault tests, forecasts were observational and preparation and pacing were disabled. The 100 ms measured delta target and five-second client budget remained in effect. Killing the CLI after independently observing all five receivers stopped returned service to the source. All 1,585 writes survived and the maximum gap was 3,430 ms.

In the subsequent `huge` move, the destination accepted four writes while the activation reply was missing. The guard followed the committed owner and all 1,731 writes passed. Hold to ready took 792 ms and the largest write gap was 846 ms. The final observational projection was 115 ms. An enforced 100 ms forecast limit can therefore exclude moves that would have met this client budget.

These tests cover the controller and hook failures described here. They leave host loss, network partition, storage failure and a failed guard process unqualified. A reachable peer and a working traffic hook are still required for safe recovery.

### Final build and manual recovery

The repeat on `v4-final` covered the seven phase kills in the table, the staged kill, the missing commit reply and the lost rollback reply. All 2,053 acknowledged writes in those ten tests were verified. The guard followed the recorded decision in each case. The lost rollback reply still required an explicit retry. Another successful migration verified that the pair could continue.

With B as the source, the staged crash produced a maximum gap of 2,838 ms with the guard and 2,876 ms with immediate manual recovery. With A as the source, the maximum gap was 3,166 ms with immediate manual recovery and 3,615 ms after adding a 500 ms wait. One sample per condition is insufficient to assign a speed advantage. The guard's useful property is starting recovery after the controller lock is released without waiting for an operator. A separate missing activation reply with manual recovery preserved four writes at the committed owner.

## Capacity and backpressure

The `churn` fixture retained the four 512 MiB dirty rings and wrote 8 MiB of RAM and 320 KiB of ledger records per operation. Each worker used a 256 MiB stable region, a 64 MiB file and a 1,280 MiB memory limit. The API added 128 MiB to the memory limits. Staging required 5,888 MiB of reserve including per-service overhead.

With only the source staging tmpfs reduced to 9,200 MiB, cMotion sent the baseline, detected the shortage on the next pre-dump and refused before sending the first memory delta. Ingress stayed open. All 158 writes passed, with a 191 ms maximum gap. Staging capacity was restored to 24,576 MiB before the link tests.

A separate test of the HAProxy hook used a 140 ms delay and a 1,800 ms lease. The median of three deliberately invalid sequence POSTs was 142.8 ms while leased. Median GET latency was 3.1 ms. After expiry every POST finished within 3 ms, and after explicit release every POST finished within 2 ms. Replaying the same lease preserved its deadline. A release with another transaction ID failed. The application sequence and controller journal were unchanged by the test.

For the bandwidth tests, a temporary Linux traffic control rule limited A's SSH traffic to peer B to 850 Mbit/s. It left client traffic outside the limit. Each run started on A with the same application and a longer ledger. The six-round cap includes the baseline. The configured pacing treatment added 200 ms per write for one round with a 30-second lease. These are pressure experiments. The delay is deliberately larger than the 10 ms setting used in the ordinary moves.

The first paced trial reached 90% of estimated copy capacity on successive passes. cMotion issued one lease lasting 22.9 seconds, then declared a stall on the very pass that had been copying pages dirtied **before** the lease. The controller had no measurement of how much changed while the delay was in effect. The controller released the lease and all 2,189 writes passed. The unpaced control reached the round limit with all 3,285 writes intact.

The revised controller starts pacing only if there is room to sample once after the lease. It postpones the stall check for that one pass. Every pass still enforces the round, elapsed-time, capacity and admission limits. Both machines were rebuilt and the same saturated link was tested again.

| Run | Last memory delta | Whole job | Writes/s | Request p99 | Largest gap | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Original pacing | 2,056 MiB | 132.5 s | 16.18 | 247 ms | 266 ms | Stall after 5 passes |
| No pacing | 2,056 MiB | 171.7 s | 18.82 | 55 ms | 195 ms | Round limit |
| Revised pacing | 768 MiB | 180.7 s | 15.85 | 248 ms | 554 ms | Round limit |

The measured memory delta declined **63%** from the leased pass to the following pass. Estimated delta time fell from 22,163 to 8,037 ms. cMotion released the lease after 22.9 seconds. Ingress remained open on A and all 2,906 writes passed. The unpaced run still had a 2,056 MiB memory delta on the sixth pass. The link limit was removed after each job and the original queue discipline verified. The final disk baseline was larger than the first, so the job durations are unsuitable for attributing a speedup. This trial demonstrates a reduction in dirty data at a cost to foreground operations. None of the three attempts converged within the configured limits.

## Default behavior against the previous commit

On the same live `pocket` project, the run order was ten moves with `v4-final`, twenty with `19be729`, then ten with `v4-final`. Both builds used the same pinned runtime, readback, staging, readiness checks, write generator, proxy and hosts. Optional guard, preparation, pacing and forecast enforcement were off. Protocol 4 still measured stop offsets and calculated forecasts. Changing both hosts together avoided mixed protocols. Between builds the test used an ordinary bootstrap and stop of the idle `demo` fixture to leave a compatible last receipt. It never edited the controller journal. The `pocket` workload continued with the same generation history and growing ledger.

Each build contributed ten moves in each direction. The first ten and last ten current-build moves are paired in order with the corresponding previous-build moves. Pairing controls direction. The order places the comparison build in the middle to reduce the effect of steady ledger growth.

| Metric | Previous commit | Current build |
| --- | ---: | ---: |
| Completed moves | 20 / 20 | 20 / 20 |
| Verified writes | 3,966 | 3,912 |
| Median source stop | 141 ms | 139.5 ms |
| Median hold to ready | 558.5 ms | 550 ms |
| Median maximum gap | 573.6 ms | 567.2 ms |
| Worst gap | 641.5 ms | 612.2 ms |
| Median whole job | 8.846 s | 8.852 s |
| Median client throughput | 17.43 writes/s | 17.16 writes/s |
| Pooled request p95 | 54.4 ms | 54.4 ms |
| Pooled request p99 | 68.3 ms | 146.4 ms |
| Pooled request p99.9 | 593 ms | 584 ms |
| Slowest request | 631 ms | 602 ms |

The current build had a shorter maximum gap in 14 of 20 pairs. Median paired changes were −11.4 ms for that gap, −3 ms for source stop and −1 ms for hold to ready. These small differences and the higher pooled p99 give **no clear overall speedup for the default policy**.

The p99 is the nearest rank across all requests in each build. Requests over 100 ms increased from 39 of 3,966 (0.98%) to 43 of 3,912 (1.10%), crossing the one-percent boundary. Each build had 20 such requests on the first destination response. All the others completed on the source. For a diagnostic view excluding only the first destination response per move, p99 was 57.3 ms before and 58.3 ms after. The two current-build batches had pooled p99 values of 147.8 and 58.9 ms. The full table includes every request.

Across the current build's 100 service stops in this comparison, the verifier made 106 Docker inspections and consumed zero wait notifications. Median slowest-service offsets from the start of the checkpoint were 73 ms for process exit observation, 77.5 ms for dump completion, 119.5 ms for Docker confirmation and 140 ms for unmount. These are independent medians across parallel services. In separate Docker exit probes on both hosts the wait endpoint returned successfully when awaited directly. The live results do not attribute a speedup to notifications. Keep the authoritative identity, stopped-state, unmount and fencing checks.

## Single-container clients

The [per-move results](results/2026-12-29-ec2-moves.csv) and [client series](results/2026-12-29-ec2-clients.csv) cover separate file services. The initial series used a target of 100 writes/s, open ledger files, a persistent ping stream, stopped restore, readback, guard, pacing opt-in and a 75 ms forecast lead. Neither service had a selected promotion region. Each move alternated hosts. The verifier checked boot identity, backend order, RAM and file contents, open-file offsets, the complete ordered ledger and the state seen through the persistent connection. It counted both individual request times and gaps between completions.

| Series | RAM payload | File / disk | Moves | Writes | Pings | Worst write gap | Worst ping gap | Slowest request |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `demo1` | 1 GiB | 64 MiB / 2 GiB | 8 | 4,829 | 768 | 523 ms | 715 ms | 716 ms |
| `bulk1` | 2 GiB | 1 GiB / 4 GiB | 6 | 10,997 | 1,850 | 553 ms | 820 ms | 887 ms |

Both series completed without client errors. Median hold to ready was 476 ms and 526 ms respectively. The single-container client submits writes on a schedule. Its latencies are not directly comparable to the Compose loop, which waits for each write to complete.

### Overload and recovery

In `demo-refusal` a 1 ms target forced a pre-copy refusal. The source kept serving and the client recorded 676 writes and 103 pings.

**The 200 writes/s trial failed.** During `demo2` the readiness probe failed before the controller held ingress. The source stayed active. One of 2,089 attempted writes returned HTTP 503. The slowest request took 5,429 ms, exceeding the five-second budget. The largest gap between completed pings was 4,955 ms. The controller rolled back and the original checker returned an error. This test establishes a limit of the tested application, proxy and storage combination. It does not identify a single root cause.

An independent replay retained the failed request, checked that every submitted operation ID appeared exactly once, and recomputed the state chain and ledger from the 2,088 acknowledged operations. The source sequence advanced exactly from 5,505 to 7,593. The RAM ring, payloads, file offset, full ledger digest, 14 successful pings and process identity all matched. The failed write was absent from the ledger.

At 100 writes/s again, the same process completed all six moves in `demo-recovery`, with 3,807 more writes and 607 pings. The slowest request was 748 ms. The original five-second threshold remained in force. The overload attempt stays in the client series as a failure. The per-move file contains completed moves only.

For a separate integrity replay, set `RAW` to the private trace directory. The first command reports one failed run and one request error across 11,400 ledger records. The second verifies 10,997 records. The client series include 3,342 successful pings in total. The ordinary checker and default audit still reject the failed request.

```sh
python3 -B tests/live/audit.py --acknowledged-only \
  "$RAW/demo1.json.gz" "$RAW/demo-refusal.json.gz" "$RAW/demo2.json.gz" "$RAW/demo-recovery.json.gz"
python3 -B tests/live/audit.py "$RAW/bulk1.json.gz"
```
