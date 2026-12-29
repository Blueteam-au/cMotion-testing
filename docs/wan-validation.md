# Sydney to Frankfurt live migration, 29 December 2026 UTC

The [follow-up transport comparison](transport-validation.md) repeats the crossing on a fresh pair of hosts using tuned SSH and direct TCP over the same WireGuard link.

Three of five completed one-way moves met the strict **under 1,000 ms** target on every measured interval. The largest passing move had only **4.2 ms** of headroom. The experiment establishes feasibility for specific synthetic workloads. It does not establish a reliable upper bound. The runs used different settings and workloads, with one successful crossing per fixture.

| Completed move | Writes/s offered | Hold to activation | Write gap | Persistent ping gap | Slowest request | Result |
|---|---:|---:|---:|---:|---:|---|
| 128 MiB ledger, demo2 | 10 | 675 | 943.69 | 947.01 | 896.82 | Pass |
| Tuned SQLite, sqlring5 | 20 | 687 | 919.97 | 1,060.80 | 1,044.09 | Miss |
| 2 GiB ledger, bulk1 | 20 | 754 | 986.02 | 1,271.98 | 1,221.32 | Miss |
| Tuned SQLite with queued release, sqlqueue3 | 20 | 695 | 937.74 | 935.63 | 911.33 | Pass |
| 2 GiB ledger with queued release and TCP tuning, bulkqueue1 | 20 | 738 | 972.94 | 995.82 | 945.23 | Pass |

All times are milliseconds. Each client maximum covers the full trace, including pre-copy. A gap is the interval between consecutive successful completions on the same stream. The write client opens connections at a fixed rate. The second client keeps one connection to Sydney ingress open and sleeps 50 ms between pings. It never reconnects. Both streams go through the proxy. The backend connection to the original container is drained. These tests do not demonstrate transparent migration of arbitrary established TCP sessions.

## What ran

Two disposable EC2 m7i.2xlarge hosts in ap-southeast-2 and eu-central-1 used matching Intel Xeon Platinum 8488C CPUs, NixOS, Linux 6.18.70, Docker 29.10.1 and CRIU 4.3.1. Each had 32 GiB RAM, 24 GiB tmpfs staging and a 64 GiB encrypted gp3 root volume. A private WireGuard link carried SSH and an already-open HTTP/2 hop between lab proxies. The initial ten-ping mean was 261.2 ms. Later warm HTTP probes took about 250 ms. Clients, ingress and the controller stayed in Sydney. The receiver ran in Frankfurt. No synthetic delay, rate cap or application write pacing was applied.

The [lab procedure](../tests/live/wan.md) explains the optional settings. The controller used ordinary restore with local lazy paging, dm-era tracking, readback, the recovery guard and a 999 ms ceiling. The initial residual target was 415 ms. Later attempts tightened it to 380 ms. The default 50 ms balanced target cannot accommodate even one round trip on this route. A controller admission estimate excludes the client trip after activation. All five holds met the target, but two client traces missed it.

## Where time went

- A deterministic empty-stream test at 250 ms RTT measured six serial round trips for disk, memory, restore and health probe. The opt-in pipeline reduced that wait from 1,500 to 250 ms. The worker still verifies each layer in order. The controller still requires source fencing, a durable restore decision and successful replies before commit.
- The first ledger attempt stalled before hold at a projected 1,064 ms. Compressing eligible live memory deltas as well as the final images let the same process move at 10 writes/s. The final 393,216 disk bytes and 476,081 encoded memory bytes fit in less than 1 MB.
- cMotion baselines averaged 7.55–7.80 MB/s with the original SSH window. A direct TCP test inside the tunnel moved 128 MiB in 13.53 s. Larger kernel buffers and explicit 64 MiB socket buffers moved 256 MiB in 5.09 s. The tests have different lengths and include startup. Larger kernel buffers alone left the sqlring4 cMotion baseline at 7.73 MB/s. The 2 MiB SSH session window divided by 250 ms is 8.39 MB/s before overhead.
- From sqlring5 the disposable receiver used the [32 MiB SSH window build](../tests/live/wan-window.nix). Its first memory baseline took 2.152 s for 154,835,285 bytes. Including disk, that baseline averaged 15.18 MB/s. The first large baseline averaged 26.67 MB/s. The final large test also used BBR on A and an initial congestion window of 32 segments on both private peer routes. It averaged **60.13 MB/s** across 3.248 GB in 54.018 seconds. Rates here divide baseline payload bytes by the full measured transfer time, in decimal MB/s.
- The large fixture allocated 2 GiB random RAM and an 8 MiB mutable ring, with a 1 GiB random file on a 4 GiB volume. In the final test only 851,968 disk bytes and 485,822 encoded memory bytes moved in the stopped phase. Stop took 187 ms, final transfer 314 ms and restore 115 ms. All 1,280 writes and 1,185 pings verified. Both queued variants gave older held requests a head start. The final large test changed several settings together, so the contribution of each change is unknown.

## Refusals and recovery

The [15-attempt CSV](results/2026-12-29-wan.csv) includes seven refusals before hold, three aborted holds and the five completed moves. Empty cells are unavailable or inapplicable. A rejected move never counts as a passing migration.

The ordinary SQLite fixture repeatedly sent about 148 MB of memory even at five writes/s. Isolating its stable mapping reduced later memory passes to roughly 11–13 MB, still too large. Two fresh variants isolated the mutable ring from other allocations too and requested a 256 KiB page cache. They retained full synchronous SQLite writes and an open connection. Neither result qualifies an arbitrary unmodified database.

On sqlring1 the projected interruption rose to 1,002 ms after journal sync. Stop was never issued, but reconnecting for rollback held ingress for 3,868 ms. The worst client gap was 4,694.73 ms. Two subsequent attempts failed application pressure checks. After 100 read-only warm-up probes, the next run hit the round limit. The revised controller journals a pre-stop refusal and reopens the still-live source before distant cleanup. Two tests added 300 ms to the hold hook. Their holds were 387 and 385 ms. The second had a 387.57 ms worst gap. This shortcut cannot be used if stop may already have been issued.

Fourteen retained client traces contain **13,264 writes and 14,844 pings with zero recorded request errors**. The workstation ran out of space saving the first injected abort trace, sqlqueue1. Its controller receipt survived. Later runs saved traces on the lab host first. The sqlqueue checks cover the retained suffix starting at sequence 499, without a full replay of the missing prefix. The other six workload histories passed replay from empty ledgers. All seven final health checks and state snapshots matched the recorded owners and last retained client states, including the SQLite integrity checks.

## Teardown

Sydney launched at 04:12:39 UTC and Frankfurt at 04:13:03 UTC. Termination requests went out at 04:38:16 and 04:38:19 UTC. By 04:39:10 UTC both instances were terminated and there were no remaining tagged volumes, network interfaces, security groups or EC2 key pairs. The local temporary operator key was removed. The Sydney tunnel transmitted about 12.49 GB across all tests, including transport benchmarks and unsuccessful attempts. Tunnel counters are not a billing record.
