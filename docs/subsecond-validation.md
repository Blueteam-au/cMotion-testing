# Container migration on two EC2 hosts, 29 December 2026 UTC

## Results

The final build (`a81053b94a`) completed **60 of 65 migration attempts**, 30 in each direction. Each completed move met the **under 1,000 ms** target across the controller and client measurements. The median client switch gap was **535 ms**, the 95th percentile was **692 ms** and the worst was **764 ms**. The longest individual request took 754 ms. The controller measured a median **498.5 ms** hold through activation and a worst hold of **783 ms**.

Five attempts ended before traffic was held. Three were deliberate limit tests covering application overload, a strict 500 ms ceiling and a 100 Mbit/s link. Two unexpected failures involved memory availability and huge-page preparation. Both subsequently moved. All 52,296 writes and 6,657 pings across the final build's 30 client runs passed verification, including the five refusals.

| Workload | Moves / attempts | Median client switch gap (ms) | Worst client gap (ms) | Longest request (ms) | Longest hold (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `demo` | 39 / 40 | 523 | 692 | 673 | 519 |
| `bulk` | 4 / 4 | 642 | 693 | 690 | 565 |
| `pocket` | 11 / 13 | 551 | 651 | 641 | 638 |
| `churn` | 2 / 2 | 737 | 764 | 754 | 783 |
| `huge` | 4 / 6 | 620 | 670 | 660 | 644 |

For each move, the switch gap is the time between the last successful response on the old owner and the first on the new owner. Where there are two streams, use the larger of the write and ping gaps. The percentile uses nearest rank over 60 moves. The worst gap and request time cover the entire client run, including preparation. The aggregate gives more weight to the 39 small single-container moves. It is specific to this workload mix and host pair.

**500 ms remains a preference.** The final build reached it for 32 of 60 controller holds and 10 of 60 client switch gaps. None of the 25 continuous runs containing a move stayed at or below 500 ms on every measure for the entire run. An individual switch can meet that goal even if another switch in the same run exceeds it.

Across **all six builds**, 67 client runs covered 110 attempts, 95 completed moves and 15 rollbacks. There were 106,307 verified writes, 7,748 pings and zero request errors. Of the 95 completed moves, 94 met the one-second target. The two earlier timing misses were a completed move with a 1,100 ms client gap (`c05-reverse`) and an overload refusal with a 1,689 ms request (`d02-200`). Both remain in the data.

## What counts as a pass

The goal is a total interruption **below 1,000 ms**, preferably **500 ms or less**. The client ran through preparation, every live pass and activation. It recorded each request and measured gaps between successful completions using a monotonic clock. A qualifying run needs all of the following.

- Every request succeeded. Every response time and every gap between completions stayed below one second.
- The controller's hold through activation acknowledgement also stayed below one second.
- The final owner, route, process identities, memory, files and ledgers passed the workload checks.

A refusal with continuous service is still a failed move. A completed migration can still miss the timing goal. The maximum client gap can include time already spent waiting before the hold and time spent serving the first request on the new owner. Compare all three clocks. The controller's admission estimate can prevent a risky stop. It cannot guarantee the duration once checkpointing has started.

The [client results](results/2026-12-29-subsecond-clients.csv) show one row per continuous run. Some single-container runs include multiple moves. The [move receipts](results/2026-12-29-subsecond-moves.csv) include both directions and all rollbacks. The [high-write rounds](results/2026-12-29-subsecond-pressure.csv) show when the delay changed and how much data remained. Times are in milliseconds unless otherwise marked. Blank fields indicate that a stage or measurement was absent. `checker_exit` preserves the original test verdict, including unexpected refusals. `under_1s` and `preferred_500ms` check timing and request errors, so read them alongside `commits` and `rollbacks`.

## Environment

Two On-Demand Linux `m7i.2xlarge` hosts in one `us-east-1a` subnet each had eight vCPUs, 32 GiB RAM, 24 GiB of private tmpfs staging space and a 128 GiB encrypted gp3 disk. A ran the controller and a separate HAProxy per workload. B ran the client. The pair ran NixOS 26.11, Linux 6.18.70, Docker 29.10.1, runc 1.5.3, CRIU 4.3.1 with local paging and HAProxy 3.5.1. The tests used dm-era tracking, readback verification, five restore slots, stopped-target staging and the local recovery guard. The [earlier qualification](ec2-validation.md) used a longer budget.

The AWS Price List returned US$0.4032 per [EC2 instance hour](https://aws.amazon.com/ec2/pricing/on-demand/), US$0.08 per [gp3 GB-month](https://aws.amazon.com/ebs/pricing/) and US$0.005 per [in-use public IPv4 address hour](https://aws.amazon.com/vpc/pricing/). The estimate for two hours on this pair is **US$1.69** before tax and data transfer. This is a list-price estimate for this qualification only.

Both instances launched at 01:57:26 UTC. Before teardown all five workloads passed health checks on their recorded owners, the proxy routes matched and neither host had an active throttle, worker reservation, staged slot, recovery guard or lab rate cap. AWS recorded termination requests at 03:56:36 UTC and confirmed both instances terminated by 03:57:08 UTC. A separate inventory check at 03:57:25 UTC found zero tagged volumes, network interfaces, security groups and EC2 key pairs. The workstation's temporary operator key and control sockets were removed.

The migration link was either unshaped or restricted with a Linux token bucket on the source, matching SSH traffic to its peer. The reverse direction matches SSH replies because A initiates connections to B. Client HTTP traffic was outside the filter. Each cap gives the configured ceiling. Actual throughput varied. In each shaped trial the harness checked the configured rate and recorded transmitted bytes and drops before removing the queue. No run simulated WAN latency.

| Workload | Stable RAM per worker | Additional writable RAM per worker | Initial file per mount | Capacity per mount | Traffic |
| --- | ---: | ---: | ---: | ---: | --- |
| `demo` | 1 GiB | 8 MiB | 64 MiB | 2 GiB | Fixed rate plus persistent pings |
| `bulk` | 2 GiB | 8 MiB | 1 GiB | 4 GiB | Fixed rate plus persistent pings |
| `pocket` | 128 MiB | 16 MiB | 64 MiB | 2 GiB | One write at a time |
| `churn` | 256 MiB | 512 MiB | 64 MiB | 8 GiB | One write at a time |
| `huge` | 1 GiB | 512 MiB | 256 MiB | 8 GiB | One write at a time with huge-page preparation |

Single containers dirtied 64 KiB and appended a synced 4 KiB record per operation. Each Compose project ran four workers and a diskless API. One request updated all four workers and synced three named volumes and two bind mounts. The client waited 10 ms between a response and its next request. `pocket` changed 256 KiB of RAM and appended 20 KiB per operation. The two high-write projects changed 8 MiB of RAM and appended 320 KiB. Ledgers grew across runs, so later baselines carried more disk data. The tests do not cover the [66 GiB configuration](compose-validation.md#transparent-huge-pages) or an arbitrary production workload.

## Reproduction

See the [single-container procedure](../tests/live/README.md) and [Compose procedure](../tests/live/compose.md#combined-migration-policy) for the hosts and lab proxy. The following commands render the five workloads together. Set `A` and `B` to the two private addresses and use a fresh directory. Port 8080 belongs to `demo`, so the selection excludes `atlas`. Validate both configurations before installing them.

```sh
make build
mkdir -p .local/subsecond
for NODE in a b; do
  base=".local/subsecond/$NODE"
  python3 -B tests/live/config.py "$NODE" "$A" "$B" 1024 2048 --bulk > "$base-single.json"
  python3 -B tests/live/stack_config.py "$NODE" "$A" "$B" --compact \
    --constrained-churn --prepare-huge --auto-recover --forecast-lead-ms 75 \
    --profile availability --pace-delay-ms 50 --pace-max-delay-ms 250 \
    --pace-lease-ms 30000 > "$base-stack.json"
  jq -s '.[0].workloads as $single | .[1] | .workloads = ($single + (.workloads | {pocket,churn,huge}))' \
    "$base-single.json" "$base-stack.json" > "$base.json"
  ./bin/cmotion --config "$base.json" validate
done
```

The progressive policy allowed 16 passes including the baseline and up to 1,200 seconds in the test harness. It checked a 350 ms application latency limit and 32 outstanding backend requests unless stated otherwise. The controller preferred 500 ms and enforced a 999 ms estimated ceiling, except for the 500 ms strict profile. `reserve_ms` includes the drain and fixed overhead. A recent reverse move can increase these reserves. `forecast_pause_ms` retains the configured drain. On builds recording `projected_ms`, that column uses the actual elapsed hold at the final check before stop. `final_wall_ms` measures elapsed transfer time. The slowest disk and memory streams can overlap and belong to different workers.

| Policy in the CSV | Configuration changes from the command above |
| --- | --- |
| `standard` | Availability profile with 100 ms transfer target |
| `strict` | Ultra-low-latency profile with a 35 ms transfer target and a 500 ms ceiling |
| `maintenance` | Maintenance profile with 200 ms transfer target |
| `limited` | `--profile maintenance --target-delta-ms 300 --overhead-ms 475` |
| `no-pace` | Maintenance profile without pacing, retaining both feedback limits |
| `foreground` | Balanced profile with a 125 ms maximum write delay and 220 ms application limit |
| `compressed-foreground` | Foreground policy plus `--compress-final-memory` |
| `overload` | Availability profile with a 100 ms maximum delay, 180 ms application limit and 20 outstanding requests |
| `compressed-100` | Availability profile plus `--compress-final-memory` |
| `compressed-200` | Maintenance profile plus `--compress-final-memory` |
| `compressed` | The same 300 ms target and 475 ms fixed reserve as `limited`, plus `--compress-final-memory` |

At the time of these trials all Go files lived in the repository root. The build labels are the first ten hex characters of SHA-256 over `go.mod` followed by those Go files in filename order, including tests. Both hosts built the same package from the same Go inputs. Each upgrade took place between transactions. The workloads kept their owners, processes and ledgers.

| Build | What changed during the qualification |
| --- | --- |
| `e69bd8860f` | Progressive leases, feedback, profiles, total time accounting and per-service final transfers |
| `f6c71c9333` | Overlapping dm-era windows, fast unmounted checks and faster increases under sustained pressure |
| `6d0865a821` | Earlier pressure checks and time for the final hooks in the live forecast. The lab now recognizes the single-container `GET /op/` writes. Compose writes already used POST. |
| `bea64064d9` | Interruptible proxy delays, explicit final budget measurement, scan cost alongside a slow payload and another live pass when it could double the available margin |
| `351b9b25be` | Optional compression of the final memory images. The default remains off. |
| `a81053b94a` | Single final feedback check after both workers confirm readiness. The forecast uses the previous check's measured cost. |

## Convergence at 850 Mbit/s

On the first unpaced attempt (`c01-plain`) the workers rewrote nearly the entire 2 GiB ring in every pass. The last live transfer estimate was 22,186 ms. Traffic stayed on the original owner. The first adaptive run (`c02-adaptive`) got down to 40.5 MiB of RAM in 16 rounds. Its 420 ms transfer estimate still exceeded the 200 ms target. The next revision overlapped disk tracking windows and increased pacing earlier. It reached 16.3 MiB in `c03-adaptive` but declined the switch when the transfer forecast reached 202 ms after readiness.

For this link the `limited` policy raised the residual transfer target to 300 ms and increased the fixed reserve to 475 ms. The full limit remained 999 ms. The ingress ramped from 50 to 100 to 200 to 250 ms per incoming write. The client was sequential, so these delays reduced the rate of new work. On an open-loop workload a growing queue can consume that headroom. Check application latency independently and keep the limits below what the service can tolerate.

The final build's `c11-ready` illustrates the cost to users. The client completed **18.6 writes/s** with 43 ms median latency in the 20 seconds from 110 to 90 seconds before the first response from the destination. In the 10 seconds from 13 to 3 seconds before that response, throughput fell to **3.7 writes/s** and median latency rose to **246 ms**. The last four columns of the client CSV use these same windows for every completed `churn` move. The windows sample service during pre-copy and exclude the switch itself.

| Live round in `c11-ready` | Applied write delay (ms) | Changed RAM sent (MiB) | Estimated residual transfer (ms) |
| ---: | ---: | ---: | ---: |
| 3 | 0 | 2,056.8 | 22,353 |
| 4 | 50 | 2,056.7 | 22,287 |
| 5 | 100 | 1,648.7 | 17,343 |
| 6 | 200 | 892.6 | 9,417 |
| 7 | 250 | 300.5 | 3,110 |
| 9 | 250 | 34.0 | 366 |
| 11 | 250 | 15.8 | 173 |

Each pre-dump includes pages dirtied before the current lease. The first paced pass therefore still copied the full ring. After releasing the delay, holding traffic and stopping the source, the actual final image contained 24.29 MiB. It took 2.72 MiB of payload after compression. The controller spent 103 ms on the entire final transfer and 704 ms from hold through activation. The client's longest gap was 711 ms.

On return (`c12-ready`), the last completed crossing raised the drain reserve from 50 to 54 ms and the fixed reserve from 475 to 547 ms. Round ten forecast exactly 999 ms, and the falling transfer times justified one more pass for headroom. The last pre-stop projection was 903 ms. The observed hold was 783 ms, with 102 ms of final transfer and a 764 ms maximum client gap. The round trip preserved 11,329 acknowledged writes. The reverse baseline carried 13.9 GiB of disk data and 3.1 GiB of RAM and took 211 seconds while serving writes.

## Larger Compose group and capacity failures

The `huge` workload used 6 GiB of application memory across the four writers. It requested huge pages only for the four stable 1 GiB regions. All six attempts ran with readback and the 100 ms residual transfer target. All 2,241 acknowledged writes verified.

| Trial | Direction | Link | Preparation (ms) | Hold (ms) | Largest client gap (ms) | Outcome |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `h01` | A → B | Unshaped | 525 | 637 | 630 | Moved |
| `h02` | B → A | Unshaped | 434 | — | 178 | Insufficient available RAM at readiness |
| `h03` | B → A | Unshaped | 9 | 596 | 576 | Moved after freeing RAM on A |
| `h04` | A → B | 10 Gbit/s | 658 | — | 70 | Incomplete huge-page preparation |
| `h05` | A → B | 10 Gbit/s | 76 | 596 | 611 | Retry moved |
| `h06` | B → A | 10 Gbit/s | 351 | 644 | 670 | Moved |

Preparation here is the source's huge-page work, which runs before hold and in parallel with allocating the receiver. In `h02`, A had 17,476 MiB available against a 17,536 MiB requirement. Moving `demo` from A to B freed space. The retry used the same reserve. In `h04`, Linux could back only 3,728 MiB of the requested 4,096 MiB after bounded retries. The next attempt observed those pages already in place and completed preparation. Both failures kept the original owner and never held ingress. An attempted promotion can leave large pages on the source. Restoration can lose them. The results do not establish a speedup from huge pages alone.

## Single-container startup and load

The first `bulk` bootstrap hit its 2,304 MiB cgroup limit while initializing the 1 GiB file, before receiving client traffic. Docker reported an out-of-memory exit and the kernel identified the container's cgroup. The controller retained the `starting` transaction. A normal `recover` succeeded with the same image, configuration, volume and memory limit. This startup failure predates the first move, so it has no migration row. In the resulting `b01` series at 100 writes/s, all four moves completed with holds of 565, 497, 531 and 544 ms. The largest client gap was 693 ms.

The single-container move series used the original [test service](../tests/live/service.py) startup order (file SHA-256 prefix `20c1756fd5`). The revised fixture (`3327c5dee1`) finishes syncing the initial file before allocating the working set. This avoids charging both the full working set and a large dirty file to the same cgroup during initialization. The steady-state data, traffic and verification logic are unchanged. Regenerating a workload embeds the new script and changes its identity. Use fresh lab deployments.

Both hosts separately started a fresh copy of the revised test service with an empty Docker volume, the same image and the original 2,304 MiB limit. The two probes observed readiness in 17.9 and 19.0 seconds. Each instance created a 1 GiB file, accepted a write and verified its ledger position. Each cgroup reached the limit with no out-of-memory kills. These were isolated startup checks. The original move series retained its original process and volumes.

For the fixed-rate `demo` tests the client opened a connection per write and kept a separate connection open for pings. It waited 50 ms after each successful ping before submitting another. The two consecutive ten-move series (`d06`, `d07`) ran at 100 writes/s, ten moves in each direction. They verified 13,665 writes and 2,213 pings. A queued request can finish later than the first write on the new owner.

| Measurement for those 20 switches | Median (ms) | Worst (ms) |
| --- | ---: | ---: |
| Last completed write on old owner to first on new owner | 463 | 482 |
| Last completed ping on old owner to first on new owner | 544 | 692 |
| Controller hold through activation | 498 | 519 |

The slowest individual request across those runs took 673 ms. At 25 writes/s (`d08`), the largest client gap over four moves was 510 ms and the longest hold was 481 ms.

With compression enabled at the same 25 writes/s (`d10-comp`), each final memory payload shrank from about 1.66 MiB to 0.48 MiB. The whole final transfer took 64–75 ms, compared with 49–54 ms in `d08`. The largest gap rose to 522 ms. At 50 writes/s without compression (`d11-mid`), the largest gap was 538 ms. Six more uncompressed moves at 25 writes/s (`d12-repeat`) had a worst gap of 519 ms and a longest hold of 490 ms. These results support leaving compression optional on fast links.

At 200 writes/s, the early build observed 120 outstanding requests after preparing the destination (`d02-200`). It declined the move without a hold, but a request took 1,689 ms and the largest gap was 1,376 ms. The final build (`d09-early`) detected 35 outstanding requests against a limit of 20 at preflight. It declined before starting the workers. Maximum gap and request time were 532 and 635 ms. An overload refusal protects the migration path. It cannot restore the capacity of a saturated service.

## Final memory compression

These early comparisons kept the transfer and pause limits the same at each link speed. Each cell gives an elapsed time in milliseconds. The comparison uses different runs on the same growing ledgers, so ordinary timing variation and differences in the number of dirty pages remain.

| Workload and direction | Mbit/s | Trials, raw then compressed | Final transfer, raw → compressed | Largest client gap, raw → compressed |
| --- | ---: | --- | ---: | ---: |
| `pocket` A → B | 1,000 | `p15-base`, `p19-comp` | 124 → 111 | 580 → 584 |
| `pocket` B → A | 1,000 | `p16-base`, `p20-comp` | 129 → 89 | 624 → 519 |
| `pocket` A → B | 500 | `p17-base`, `p21-comp` | 225 → 122 | 688 → 591 |
| `churn` A → B | 850 | `c06-release`, `c09-comp` | 271 → 99 | 916 → 694 |
| `churn` B → A | 850 | `c07-release`, `c10-comp` | 289 → 98 | 928 → 698 |

In `c09-comp`, the final 24.32 MiB of RAM took 2.73 MiB of image payload on the wire. The full transfer still included disk data, scans, verification and protocol overhead. In the reverse direction, `c10-comp` needed 162 seconds to copy the initial disk and memory while the client kept writing. The actual traffic hold took 713 ms. The two runs verified 9,832 writes. These synthetic workloads have compressible final images. cMotion gives no admission credit for future compression and falls back to raw data when an image does not shrink enough.

The first 500 Mbit/s reverse control, `p18-base`, completed with a 717 ms client gap. The first two compressed return attempts, `p22-comp` and `p23-comp`, both stopped before hold. The forecasts rose from 289 to 307 ms and 282 to 304 ms during readiness. Compression runs after stop, so neither attempt sent a compressed image.

The controller used to probe the application immediately before worker readiness and again immediately afterwards. Build `a81053b94a` takes the last boundary reading after readiness, keeps the periodic checks and checks the elapsed time again before hold. With the same policy and 500 Mbit/s limit, `p24-ready` returned to A on a 247 ms final forecast. The next two moves also completed. Maximum client gaps were 559, 618 and 651 ms, with 2,150 verified writes in total.

The following round trips used the final build and the same `pocket` deployment. Each pair starts on A. The figures below give the largest gap between completed client writes in each direction.

| Link | Policy | Trials | A → B (ms) | B → A (ms) |
| --- | --- | --- | ---: | ---: |
| 1 Gbit/s | `compressed-200` | `p29-gig`, `p30-gig` | 561 | 534 |
| Unshaped | `standard` | `p31-fast`, `p32-fast` | 551 | 513 |
| 10 Gbit/s | `standard` | `p33-fast`, `p34-fast` | 524 | 496 |
| 10 Gbit/s | `compressed-100` | `p35-fastcomp`, `p36-fastcomp` | 558 | 511 |

At 10 Gbit/s, compression cut the memory payload to about 2.7 MiB from 9 MiB. Neither client gap improved. In `p34-fast` the client gap was below 500 ms, but the controller measured 516 ms through activation acknowledgement.

## When the limits prevented cutover

On the unshaped link, `p27-strict` ended with just 12 ms of estimated payload time, below the strict 35 ms target. Scans and verification brought the measured transfer to 73 ms. With the 25% margin, 50 ms drain reserve and 400 ms fixed reserve, the estimated total was **542 ms**. cMotion declined the move under the strict 500 ms ceiling. The largest client gap was 482 ms during pre-copy. A declined migration can still slow down a running application.

At 100 Mbit/s, `p28-slow` copied the 1,508 MiB baseline in 128 seconds. After 14 live rounds including the baseline, the last pass still had 18.4 MiB of memory and 6.9 MiB of disk changes. The estimate was **2,120 ms** for the remaining transfer and **3,842 ms** for the whole interruption. The memory dirty rate stayed below the trigger for sustained saturation. The controller applied no write delay and never held traffic. All 3,646 writes verified, with a maximum gap of 160 ms.

## Why the two clocks matter

In `c05-reverse` the controller measured **789 ms** from hold through activation. The client went **1,100 ms** between completed writes. Five writes immediately before that switch each took about 300 ms, including the 250 ms ingress delay. The old proxy slept for the full delay even when the controller released it early. In a separate test a write still waited 251 ms after the lease was released at 50 ms. With 10 ms checks for release it completed in 52–61 ms, and a delayed write spanning a hold followed the new route. The [isolated test](../tests/live/proxy_check.py) exercises both cases.

The first return trip after the fix (`c06-release` and `c07-release`) had 916 and 928 ms maximum client gaps, 904 and 941 ms holds, and 8,113 verified writes. The 897 and 943 ms estimates were close in this pair. The estimated transfer sizes and actual final bytes still differed. A small sample cannot establish a reliable worst case.

In `c08-guard` the harness observed a live 50 ms throttle after round four and killed its own controller. The guard explicitly cleared the matching lease before it expired and preserved the source without a hold. All 4,279 writes passed verification. The longest gap was 245 ms. This checks recovery before stop. The [earlier fault tests](ec2-validation.md#recovery-under-writes) cover interrupted post-stop phases, which can take longer than one second.
