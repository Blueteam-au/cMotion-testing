# Sydney to Frankfurt with and without SSH

On 29 December 2026 UTC, direct TCP over WireGuard finished faster than tuned SSH over the same WireGuard link in **all nine matched pairs**. The median paired speedup was **3.14×** for the baseline transfer. The median time saving for the entire migration was **58.5%**, including receiver setup. Both transports met the strict one-second target in **seven of nine** moves. The median final transfer was 322 ms on both paths.

## Matched runs

Each row compares equivalent workloads at 20 offered writes/s. Rates and migration times are medians per transport. The last two columns show the **worst** measured interval across those runs. The test takes the maximum of the full-trace write gap, persistent ping gap, individual request latency and controller hold through activation.

| Workload | Runs per transport | SSH MB/s | Direct MB/s | SSH seconds | Direct seconds | SSH worst ms | Direct worst ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| 512 MiB file ledger | 2 | 40.3 | 115.4 | 27.53 | 11.87 | 957.19 | 932.23 |
| 512 MiB SQLite | 2 | 33.8 | 104.5 | 25.76 | 10.83 | 967.28 | 970.73 |
| 2 GiB file ledger | 1 | 61.0 | 154.2 | 61.07 | 26.51 | **1,027.47** | **1,032.35** |
| 2 GiB file ledger, huge pages | 1 | 61.6 | 155.2 | 60.32 | 26.22 | 928.59 | 931.02 |
| 512 MiB SQLite, high-entropy writes | 1 | 34.0 | 106.7 | 25.75 | 10.67 | **1,005.56** | **1,022.78** |
| Same SQLite writes, huge pages | 2 | 33.3 | 111.5 | 26.28 | 10.43 | 995.37 | 983.78 |

The [per-run measurements](results/2026-12-29-transport.csv) are in execution order. Each consecutive pair used opposite transports. Baseline rate ratios ranged from 2.36× to 3.49× and time savings from 50.6% to 62.2%. Direct's worst interval ranged from 25.0 ms shorter to 17.2 ms longer than its SSH partner. The median paired difference was 4.9 ms longer. The [reproduction procedure](../tests/live/wan.md#direct-tcp-comparison-inside-wireguard) lists the order and build options.

## Why the pauses stayed close

All nine direct moves needed one live delta after the baseline. All nine SSH moves needed two. Across the first eight moves, median baseline rate rose from 35.0 to 108.6 MB/s and median migration time fell from 25.76 to 11.21 seconds. Median hold through activation was 692.5 ms over SSH and 692 ms direct. The median of each trace's worst client interval was 956.32 and 949.31 ms respectively.

The ordinary 2 GiB file ledgers each sent about 3.25 GB in the baseline while clients were still writing. During the stop they sent just 1.2–1.4 MB of disk blocks and encoded memory. Final transfer including the receiver acknowledgement took 325 ms over SSH and 329 ms direct. After activation a client still had to complete a request through the Sydney proxy to Frankfurt and back. A controller hold below one second can therefore miss the client target.

For the second 2 GiB pair the application requested transparent huge pages on a dedicated, fully resident, private anonymous mapping. Both receipts confirmed 2,097,152 KiB of huge pages before pre-copy. Source stop fell from 187 to 107 ms over SSH and from 186 to 107 ms direct. Both moves then passed. The application mapping and huge-page policy changed together. A single pair cannot establish a repeatable benefit for arbitrary applications.

The first SQLite variants repeated a 32-byte state throughout each dirty 64 KiB region. The high-entropy fixtures regenerated a different 64 KiB block for every write, inserted its first 4 KiB into SQLite and kept the full block in the RAM ring. Both variants used full synchronous commits, a rollback journal, an open database connection and a requested 256 KiB page cache. The direct high-entropy run sent 1.58 MB of encoded final memory versus 0.49–0.50 MB for the first two direct SQLite runs. Its slowest request was 999.31 ms, yet the 1,022.78 ms completion gap failed the target.

Four fresh high-entropy SQLite copies requested huge pages for the stable 512 MiB mapping. All four confirmed 524,288 KiB of coverage. Source stop took 115–129 ms, down from 148–171 ms on the preceding pair. The worst client intervals were 973.53 and 995.37 ms over SSH, and 983.78 and 983.46 ms direct. The narrowest pass left only **4.63 ms** of headroom.

Every controller classified its own hold as within limit. The worst client interval exceeded the corresponding hold by 232–285 ms. For a client-facing objective, budget for the post-activation network path, application processing and request spacing as well as the hold. These runs do not establish a hard client bound.

## How to read the measurements

- Each move used a fresh workload on the same two EC2 m7i.2xlarge guests, with Linux 6.18.70, Docker 29.10.1 and CRIU 4.3.1. These hosts were separate from the [first WAN test](wan-validation.md). The private WireGuard round trip averaged 250.2 ms initially and about 258.2 ms later. No artificial delay, transfer rate limit or application pacing was configured.
- Both modes used the same worker build, pipelined WAN protocol, final and live-delta memory compression, disk readback, 380 ms transfer target and 999 ms controller ceiling. Both used a 1,380-byte WireGuard MTU, 128 MiB TCP buffer ceilings, initial congestion window of 32 segments and BBR on the sender. SSH used the [32 MiB session window](../tests/live/wan-window.nix). This comparison includes differences in transport startup, flow control and data handling. It cannot isolate SSH cipher cost.
- The [lab-only patch](../tests/live/direct.patch) passed the worker protocol over one TCP connection inside WireGuard. Administrative SSH distributed a per-run ticket and launched the one-use receiver. No migration payload used SSH in a direct run. The normal build retains SSH. The direct worker relies on WireGuard for encryption and has no persistent listener or reconnect mechanism.
- Baseline MB/s is the first round's memory plus disk payload bytes divided by its full transfer time and 1,000,000 bytes per MB. It excludes packet overhead. The job duration runs from the controller's start through completion. The reported migration time adds the separate direct receiver setup. SSH connection startup is already in its job. Harness time also includes client orchestration and state snapshots. Bootstrapping a fresh service and warming the HTTP/2 path precede the timer.
- Ingress, client and controller stayed in Sydney. The client opened a new connection per write and kept a second connection to the proxy for pings 50 ms after each reply. A gap measures successive successful completions on one stream. The proxy held requests during cutover, gave older requests a head start at release and used a warm HTTP/2 connection to Frankfurt. These measurements cover proxied HTTP. They do not establish transparent continuity of arbitrary TCP sessions.
- Small fixtures used 512 MiB of random stable memory, an 8 MiB ring and a 1 GiB volume. File ledgers seeded 256 MiB of random disk content and SQLite seeded 64 MiB. Large file ledgers used 2 GiB of random stable memory, the same ring and a 1 GiB random file on a 4 GiB volume. Each pair began with empty ledgers. Earlier definitions and owners were preserved as new fixtures were added. The workloads are synthetic and the samples are too small for a service guarantee.

## Integrity and teardown

All 18 moves committed to Frankfurt. All 18 traces replayed from empty ledgers with **9,326 writes, 8,145 pings and zero recorded request errors**. The shorter runs naturally contain fewer operations. All final health checks passed. The last state retrieved through Sydney ingress matched each trace, including the process identity, memory, ring, file and ledger digests. SQLite verification also ran its integrity check. Neither host retained a recovery guard, one-use ticket or direct listener.

Sydney and Frankfurt launched at 05:06:27 and 05:06:30 UTC. Termination was requested at 05:33:44 and 05:33:47 UTC. By 05:34:44 UTC independent checks confirmed both instances terminated and no tagged volumes, network interfaces, security groups or key pairs remained. The local temporary operator key was removed. Sydney's WireGuard transmit counter reached 24.76 GB across the full experiment. This includes protocol traffic and may differ from billable transfer.
