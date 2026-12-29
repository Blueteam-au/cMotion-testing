# Delaying source exit during live migration

On 29 December 2026 UTC we tested whether cMotion could retire the source **after the destination took ownership and started serving**. The fastest sequence on the Sydney to Frankfurt route started the filesystem freeze and the final checkpoint together, after draining requests. The original process remained alive and frozen through transfer and receiver verification. The worker killed it during cleanup.

**All eight Frankfurt overlap moves met the one-second target.** Their median application hold was **646 ms** and their largest client gap was **992.68 ms**. The tightest pass left just 7.3 ms. A forced rollback took longer than one second even with healthy workers already connected. These results support more testing on isolated single-writer workloads. The ordinary cMotion build still requires source exit and unmount.

[Explore the measurements offline](results/2026-12-29-freeze.html) · [Download 48 matched runs](results/2026-12-29-freeze.csv) · [Reproduce the experiment](../tests/live/freeze.md)

## Successful migrations

All measurements below are milliseconds. Each row contains eight moves. The stop, hold and typical gap columns are medians. The maximum gap is the worst client completion gap in that row.

| Route | Sequence | Stop | Hold | Typical gap | Maximum gap | Below 1 s |
|---|---|---:|---:|---:|---:|---:|
| Sydney to Frankfurt | Exit first | 139.5 | 733.5 | 997.73 | 1,026.53 | 4/8 |
| Sydney to Frankfurt | Freeze then retire | 128.5 | 717.5 | 976.30 | 1,001.27 | 7/8 |
| Sydney to Frankfurt | Overlap then retire | **70** | **646** | **913.21** | **992.68** | **8/8** |
| Sydney to Sydney | Exit first | 122.5 | 413 | 419.92 | 492.02 | 8/8 |
| Sydney to Sydney | Freeze then retire | 105 | 401.5 | 421.52 | 427.19 | 8/8 |
| Sydney to Sydney | Overlap then retire | **51** | **350** | **364.32** | 506.06 | 8/8 |

In Frankfurt, overlap beat the original sequence on stop time, application hold and client gap in every matched set. The median **within-set** savings were 63.5 ms, 74.5 ms and 75.8 ms respectively. The client gap improved by 20.3–94.5 ms. These are differences calculated before taking the median. The serial freeze improved the client gap in five of eight sets, with a median paired saving of 28.4 ms.

The application hold starts as cMotion asks ingress to hold requests and ends after route activation. A client gap measures the time between successive successful completions on the write or persistent ping stream. The reported gap is the larger maximum over the full trace. Passing required a hold, both gaps and every individual request latency strictly below 1,000 ms, correct state and zero request errors. All 48 controller holds were under 1,000 ms. **Five Frankfurt moves missed on client gaps**, despite individual request latencies below 1,000 ms.

## What used the time

On the ordinary 2 GiB file ledger crossing to Frankfurt, the source change saved 101 ms in the stop phase. The hold shrank by 100 ms and the client gap by 94.47 ms. Each column through the total hold is in milliseconds. The final two columns show the independent client measurement and total migration duration.

| Sequence | Drain | Stop | Final transfer | Restore | Activate | Other | Total hold | Client gap ms | Job with setup s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Exit first | 47 | 169 | 324 | 123 | 28 | 45 | 736 | 1,003.44 | 26.32 |
| Freeze then retire | 47 | 122 | 321 | 121 | 28 | 46 | 685 | 972.11 | 27.07 |
| Overlap then retire | 48 | 68 | 320 | 128 | 28 | 44 | 636 | 908.97 | 45.64 |

Final transfer includes the receiver acknowledgement. Other time includes probes, journal writes and coordination. Across the eight Frankfurt overlap moves, the final transfer was the largest part of the hold, with a median of 332 ms. The client gap exceeded the hold by 250–274 ms. The client and proxy were in Sydney, so completing a request after activation involved a round trip to Frankfurt. Request spacing and service time also affect that difference.

The two slowest 2 GiB baseline passes were on overlap trials. Each spent about 33 seconds transferring live memory while the application continued serving, compared with about 15 seconds on the other large runs. The stop paths diverge only after that live copy. We found no configured rate limit. Both hosts reported zero network bandwidth and packet allowance overruns when sampled. The cause of this variation is unresolved. Job duration includes direct receiver setup and cleanup, and excludes bootstrapping the service, warming the proxy and verifying the final ledger.

### Where the two routes differed

The largest difference between routes was the final transfer. The biggest source of variation within the Frankfurt hold was restore. The table shows the median and observed range in milliseconds for each phase of the eight overlap moves per route. Each phase has its own median, so the columns do not sum to the median hold.

| Route | Drain | Stop | Final transfer | Restore | Activate |
|---|---:|---:|---:|---:|---:|
| Sydney to Sydney | 47 (47–48) | 51 (46–79) | 68 (57–73) | 117.5 (99–236) | 27 (26–27) |
| Sydney to Frankfurt | 47 (47–48) | 70 (48–89) | 332 (309–338) | 126.5 (116–196) | 28 (27–28) |

On the tightest overlap pass, a SQLite workload spent 72 ms stopping and 196 ms restoring. Its exit-first counterpart spent 152 ms stopping and 126 ms restoring. Most of the saving was absorbed by a slower restore. The measured client gap fell from 1,012.97 to 992.68 ms.

## What stayed live

cMotion still needs a point where the original process can no longer change application state. In all three tests, ingress queued new requests, drained work and checked the source before the final checkpoint. The ordinary build waits for the process to exit, for Docker to confirm that exit and for cMotion to unmount the source disk.

The [lab patch](../tests/live/freeze.patch) used the [runc 1.5.3 CRIU configuration annotation](https://github.com/opencontainers/runc/blob/v1.5.3/libcontainer/criu_linux.go) to leave the process signal-stopped. The worker checked the container ID and host PID, confirmed one thread, froze its cgroup and used a filesystem freeze on the dedicated ext4 device. In the serial trial the filesystem freeze followed the checkpoint. In the overlap trial it ran concurrently after foreground requests had drained.

Both frozen paths joined all those steps before sending any final data. The source remained mounted while cMotion copied the final dirty blocks and verified receiver readback. The successful freeze and the saved marker established the starting state. Later checks confirmed the marker, device identity, task identity and cgroup freeze. The experiment assumed no outside process could thaw the filesystem. There was no independent disk snapshot.

Once the destination passed its restore probe, cMotion compared the application state, checked the frozen source again, committed the new owner and activated its route. Only then did cleanup thaw the filesystem, kill the frozen source, await Docker and unmount the disk. Retirement still contributes to total job time. Ingress no longer waits for it.

## Why delaying exit alone had a limited effect

On the small Sydney file ledger, the ordinary checkpoint returned after 64 ms. Docker confirmed exit at 88 ms and the unmount finished at 98 ms. These are cumulative offsets. The serial freeze returned from the checkpoint after 47 ms and paid another 50 ms to freeze the filesystem. Both jobs recorded 97 ms in the controller's stop phase. With overlap the checkpoint returned at 49 ms and the filesystem freeze finished at 39 ms. The stop phase fell to 49 ms.

Overlap reduced the measured source stop on all eight Sydney workloads. The hold and worst client gap both improved on seven. The ordinary 2 GiB ledger was the exception. The stop phase dropped from 157 to 68 ms, while restore rose from 129 to 236 ms. The client gap grew from 492.02 to 506.06 ms. A shorter stop alone cannot ensure a shorter interruption.

## Failure before ownership changes

Each [deliberate abort](results/2026-12-29-freeze-rollback.csv) happened after the destination passed its health check and before cMotion committed ownership. The rollback path had to discard the receiver, restore the original writer and check its health before reopening ingress.

The first Sydney attempt uncovered a traffic lock. The original process resumed, but its private network namespace still held CRIU rules that blocked requests. The [CRIU 4.3.1 dump path](https://github.com/checkpoint-restore/criu/blob/v4.3.1/criu/cr-dump.c#L1851-L1855) releases the lock on a failed dump or a return to a running task. A successful leave-stopped dump followed neither path. cMotion kept ingress closed when the health probe failed.

Recovery required manual removal of the CRIU lock from that private namespace and a controller recovery. The hold lasted **63,418 ms**, including operator time. There were **89 failed writes and one failed ping**. The original PID and all **743 acknowledged writes** verified after recovery. The client trace ended before recovery, so the CSV leaves completion gaps blank for that attempt.

The revised lab build verified that the application and its network holder shared a private namespace distinct from the host. After discard it removed only the matched CRIU rules and resumed the same task. Two fresh Sydney aborts over SSH then recovered automatically with zero request errors. Serial freeze held ingress for 941 ms and the worst gap was 948.87 ms. Overlap held ingress for 816 ms and the worst gap was 829.23 ms. The original container IDs, PIDs and start times were unchanged. Replay verified 809 and 711 writes respectively.

### WAN rollback

The first direct Frankfurt abort opened fresh SSH workers for recovery. It held traffic for **4,703 ms**, with a 4,724.28 ms client gap. All 309 writes verified without a request error. A follow-up [lab patch](../tests/live/freeze-reuse.patch) kept the healthy worker connection open after the successful probe. It reread and validated the durable decision and ran the same discard-before-resume sequence. The hold fell to **1,228 ms** and the gap to **1,248.16 ms**. Both rollback attempts exceeded the client target. Reuse requires a synchronized channel and says nothing about a link failure.

There were three preliminary refusals before that follow-up. The pressure checks reported 540 ms and 479 ms, above the 350 ms threshold. We issued 60 and then 700 read-only pings without changing the threshold. A worker build mismatch then stopped an attempt before ingress was held. The service accepted 40 additional writes during that trace. We installed matching experimental binaries for the two workers and repeated the abort. The operator-side summary script failed on a missing import after the move. We corrected the script and independently replayed all three client traces. The original PID, start time and complete 582-record ledger matched, including 233 new writes on the final abort.

## Five times the offered write rate

Two [additional 512 MiB file ledgers](results/2026-12-29-freeze-load.csv) crossed to Frankfurt at 100 writes/s. Both passed with zero errors. Normal exit held ingress for 692 ms, with a 967.96 ms gap and 967.14 ms maximum latency. Overlap held it for 664 ms, with a 940.32 ms gap and **975.06 ms** maximum latency. The client completed responses more regularly in the overlap run, but its slowest individual request was slightly slower. This is one pair, separate from the matched series.

## Method and limits

- Two disposable EC2 m7i.2xlarge hosts in Sydney formed the same-region pair. A fresh Sydney and Frankfurt pair repeated the comparison. All ran NixOS, Linux 6.18.70, Docker 29.10.1, runc 1.5.3 and CRIU 4.3.1. The private WireGuard round trip initially averaged 1.35 ms locally and 250.24 ms across regions, rising to 261.96 ms during the later Frankfurt runs.
- Successful moves used [direct TCP inside WireGuard](transport-validation.md), a single-use receiver, WAN pipelining, a 380 ms delta target, 999 ms controller ceiling, live and final memory compression, dm-era and disk readback. Only the lab build changed source retirement. SSH remained available for control and recovery. No application pacing, baseline disk limit or artificial link delay was configured.
- Each path had eight matched sets at 20 offered writes/s. Each set compared a fresh copy of the same workload under all three methods. The Sydney series ran exit and serial freeze in pairs, then added overlap trials in a later build. Frankfurt used the same build for all three methods and rotated their order. Random payloads, runtime noise, host load and network conditions could vary. There is no production percentile estimate here.
- The test ledgers used 512 MiB or 2 GiB of stable random memory and an 8 MiB dirty ring. File ledgers wrote 4 KiB with `fsync` per request. SQLite kept an open connection with full synchronous commits and a rollback journal. The high-entropy variant changed a fresh 64 KiB region per write. The huge-page variants confirmed full coverage of the stable mapping before copying.
- All writes came through one controlled Sydney ingress. New writes opened individual connections. Pings reused one persistent connection and waited 50 ms between a response and the next request. The destination hop used a warmed HTTP/2 connection. This covers proxied HTTP continuity with a quiescent single-threaded writer. General TCP sessions, background writers, external side effects, loss of host control and reboot fencing need separate testing.
- In the CSV, `dump_ms`, `exit_offset_ms`, `docker_offset_ms`, `unmount_offset_ms`, `group_offset_ms` and `fs_offset_ms` share a start point. Do not sum them. The controller rounds stop time down, while source offsets round up. The difference can be 1 ms. `retire_ms` measures the later kill request through unmount and excludes the time to thaw the filesystem. Median retirement after activation was 68.5 ms on the Frankfurt overlap runs.

## Integrity and teardown

All **48 matched moves** committed. They replayed **12,575 acknowledged writes and 10,707 pings with zero recorded request errors**, including every timing miss. The high-rate pair added 2,519 writes and 388 pings. These totals exclude the rollback experiments. Final checks compared the complete response through ingress, including the boot identity, sequence and memory, file and ledger digests. SQLite also ran its integrity check.

The first parallel post-run audit of large Sydney files produced one HTTP 504. The same endpoint responded to health checks and its full checksum succeeded in 8.59 seconds on its own. We verified all workloads sequentially afterward. Both pairs finished with 27 healthy owners apiece, exactly one running application per workload, no active transaction, no remaining recovery guard and no direct listener or ticket.

The Sydney-only pair launched at 07:36:41 and 07:36:43 UTC. Termination was requested at 07:57:57 and 07:58:13 UTC, including a retry after a temporary AWS authorization error. The Sydney and Frankfurt pair launched at 07:59:27 and 07:59:30 UTC. Termination was requested at 08:25:45 and 08:25:50 UTC. By 07:59:04 and 08:27:01 UTC respectively, independent checks confirmed termination and zero remaining tagged volumes, network interfaces, security groups or EC2 keys for each pair. We removed both temporary operator key pairs. The source WireGuard transmit counters reached 36.32 GB locally and 38.04 GB across regions. These counters include test traffic and protocol overhead.
