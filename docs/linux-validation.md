# Live migration on Ubuntu, Debian and Fedora

**29 December 2026 UTC · Six matched EC2 pairs in one availability zone**

cMotion moved a running Docker Registry, SQLite workloads and a five-service Compose project on all three distributions. During nine Registry uploads, one client connection carried chunks through **A → B → A**. All twelve uploads passed a second download and digest check, including three that finished on A after a failed move.

The published [cMotion build](https://github.com/Blueteam-au/cMotion/commit/b5637c4ec073ee551c5cec447c7419fdb4529ed7) completed **57 of 59 attempts** without deliberate controller interruption. With experimental local paging, **42 of 43** completed. All 23 paging runs stayed below one second on every measured clock, including one refusal. Standard restore exceeded a second on some workloads.

[Reproduce the tests](../tests/live/linux.md) · [Move timings](results/2026-12-29-linux-moves.csv) · [Client runs](results/2026-12-29-linux-clients.csv) · [Registry uploads](results/2026-12-29-linux-registry.csv) · [Disk samples](results/2026-12-29-linux-io.csv)

## What to install

Each row describes a matched x86-64 pair. We did not move between distributions, across kernel versions or over a WAN in these tests.

| Host image | Kernel | Docker / containerd / runc | Standard CRIU | HAProxy | Host policy |
| --- | --- | --- | --- | --- | --- |
| Ubuntu 24.04.5 LTS | `7.0.0-1021-aws` | Ubuntu 29.1.3 / 2.2.1 / 1.3.4 | 4.3.1 built from source | 2.8.30 | AppArmor |
| Debian 13, Docker CE | `6.12.122+deb13-cloud-amd64` | CE 29.10.2 / 2.4.3 / 1.5.3 | Debian 4.1.1 | 3.0.11 | AppArmor |
| Debian 13, first pair | same | Debian 26.1.5 / 1.7.24 / 1.1.15, then 1.5.3 | Debian 4.1.1 | 3.0.11 | AppArmor |
| Fedora Cloud 44 | `7.3.11-200.fc44.x86_64` | Moby 29.10.2 / 2.4.3 / 1.6.1 | Fedora 4.3.1 | 3.0.32 | SELinux enforcing |

- **Ubuntu** needed a CRIU build because the configured archive had no candidate. The standard build used unmodified source.
- **Debian** worked with Docker CE and its packaged runtime. Avoid runc 1.1. The [failed restore](#debian-recovery) affected both the move and its initial rollback. Docker 26 also rejected the original Engine API v1.52 request. The CLI now uses v1.45 on both Docker 26 and 29.
- **Fedora** needed Docker's private SELinux categories on the managed ext4 mounts and restored tasks. Docker allocates fresh categories on each create. The CLI passes them to CRIU and checks the live labels. We compared Docker's labels with the task and mount labels after recovery, with SELinux enforcing throughout.

## The one-second target

A **move** is one attempt in one direction. A **run** is a continuous client trace and can contain several moves. A move commits when ownership transfers. A run passes the timing check only if every request succeeds, every inter-response gap and request duration stays below 1,000 ms, and every hold stays below 1,000 ms.

The **hold** starts when the controller requests a traffic pause and ends at activation acknowledgement. The **switch gap** spans the last response from the previous owner and the first from the new owner. The **worst gap** spans any two consecutive successful responses on the same stream, including the live copy. We take the larger gap across writes and persistent pings. A refusal can preserve service and still leave ownership unchanged.

### Fresh pairs

After the initial compatibility work, we provisioned a second pair of each distribution. This table covers all `-rc` rows except deliberate controller interruptions. Ubuntu included an earlier build while we diagnosed Registry. Debian and Fedora used the published binary throughout. Times are maxima in milliseconds.

| Pair | Restore | Moves / attempts | Runs under 1 s | Hold | Worst gap | Slowest request |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Ubuntu | Standard | 6 / 6 | 3 / 4 | 939 | 1,012 | 1,056 |
| Ubuntu | Local paging | 22 / 24 | 14 / 14 | 756 | 843 | 792 |
| Debian CE | Standard | 8 / 8 | 3 / 5 | 985 | 1,047 | 1,068 |
| Debian CE | Local paging | 14 / 15 | 8 / 8 | 905 | 937 | 977 |
| Fedora | Standard | 7 / 8 | 4 / 5 | 1,043 | 1,067 | 1,150 |
| Fedora | Local paging | 18 / 18 | 9 / 9 | 847 | 963 | 913 |

The 45 runs above had zero request failures. All 54 completed paging moves met the target. Three paging attempts rolled back. Standard restore missed the timing goal in four runs, including a Debian SQLite request that took 1,009 ms despite an 836 ms worst gap. The standard and paging rows cover different mixes of work.

For a closer comparison, the `ledger01` and `fast01` runs used the same 1 GiB ledger workload at 40 writes/s on separate volumes. These are maximum observed times in milliseconds.

| Pair | Standard restore step | Paged restore step | Standard client gap | Paged client gap |
| --- | ---: | ---: | ---: | ---: |
| Ubuntu | 552 | 126 | 1,012 | 533 |
| Debian CE | 581 | 223 | 1,047 | 655 |
| Fedora | 602 | 118 | 1,067 | 634 |

On Fedora, the first standard move projected a 528 ms hold but measured 1,043 ms. Checkpoint and stop took 268 ms, final transfer 56 ms and restore 602 ms. The return estimate rose to 1,041 ms, so cMotion retained B without holding traffic. After a planned stop and cold start for the runtime change, three more moves of that same ledger (`ledger02`) had a maximum 540 ms hold. All 1,290 writes across both runs matched the ledger.

[Local paging](../tests/live/linux.md#optional-local-paging) combined two CRIU 4.3.1 patches with runtime wrappers and stopped restore. The destination faults pages from its local checkpoint. The complete checkpoint arrives before ownership changes. These observations do not isolate the effect of each patch.

## Docker Registry

The [Registry workload](../tests/live/linux.md#docker-registry) used the published `registry:3` image, version 3.1.5, pinned by digest. The client opened one connection to HAProxy, checked each 128 KiB chunk's acknowledged range, committed the blob by digest and downloaded it for SHA-256 verification. There were no client retries. HAProxy drained backend connections at each switch. The client connection terminated at the proxy.

| Pair | Uploads verified | Full round trips | Moves / attempts | Largest gap (ms) |
| --- | ---: | ---: | ---: | ---: |
| Ubuntu | 5 | 3 | 6 / 8 | 464 during round trips, 556 across all uploads |
| Debian CE | 4 | 3 | 6 / 7 | 687 |
| Fedora | 3 | 3 | 6 / 6 | 591 |

The client sent 1,498 chunks totalling **187.25 MiB**. We fetched every blob again from the final owner and verified its length and hash.

The first two Ubuntu attempts hit a Multipath TCP listener with the image's default command. [CRIU 4.3.1](https://github.com/checkpoint-restore/criu/blob/v4.3.1/criu/sk-inet.c) rejected the socket during checkpoint. Both 6 MiB uploads finished on A after 538 and 543 ms holds. We kept the image and volume and selected ordinary TCP with [`GODEBUG=multipathtcp=0`](https://go.dev/doc/godebug) at a planned restart. The final CLI rejected the original listener during both `check` and `move` before opening a transaction. The journal stayed unchanged. The check matches socket descriptors held by the main process so Docker's DNS listener can coexist.

On Debian, `oci02` stalled during pre-copy with a 60 ms residual estimate against the 50 ms target. Ingress stayed open and all 65 chunks verified on A. A repeat with the same settings passed. A separate round trip with `targetDeltaMs=100` also passed. The total pause ceiling stayed at 999 ms.

## Disk pressure

On the first Fedora pair, a fresh 2 GiB workload had a **5.65 s gap while A was still serving**. Its largest switch gap was just 787 ms. Looking only at cutover would have missed 145 requests that took at least a second.

| Trial | Initial disk payload limit | First disk pass | Worst gap | Slowest request | Largest switch gap |
| --- | --- | ---: | ---: | ---: | ---: |
| `bulk01`, first copy | None | 13.43 s | 4,308 ms | 5,294 ms | 799 ms |
| `bulk02`, reused volume | None | 9.47 s | 785 ms | 758 ms | 785 ms |
| `fresh01`, fresh volume | None | 12.66 s | 5,652 ms | 5,632 ms | 787 ms |
| `fresh02`, fresh volume | 64 MiB/s | 22.29 s | 792 ms | 774 ms | 792 ms |

From seconds 2–7 of preparation, source disk reads averaged 120.9 MiB/s on `fresh01` and 63.7 MiB/s on `fresh02`. Average queue depth fell from 24.28 to 1.55, and full I/O pressure from 84.2% to 8.5%. The [host samples](results/2026-12-29-linux-io.csv) use kernel block counters and `/proc/pressure/io` at roughly 200 ms intervals. The 2–7 s summaries overlap the one-second bins.

The cap trades first-copy time for I/O headroom. It only throttles the first live disk payload. The three fresh pairs also passed all six capped `bulk01` moves. Repeat [the test](../tests/live/linux.md#cold-disk-copy) on the intended storage before choosing a rate. One warm repeat and two fresh copies cannot predict a production disk's performance.

## Debian recovery

The first Debian 13 pair used the distribution's Docker 26 and runc 1.1.15+ds1. The destination process came up in the wrong systemd cgroup. Its effective `memory.max` was `max` instead of 1,342,177,280 bytes. The probe blocked destination activation. The source then hit the same problem during automatic rollback.

We kept the gate closed, confirmed the source generation and removal of the destination, preserved the checkpoint, replaced the runtime on both guests and recovered the original owner with runc 1.5.3. The **181.848 s hold** includes operator diagnosis and repair. **129 writes and one ping failed**. The original process token, application state, memory and payload hashes matched on recovery. Replay included all submissions and matched the final ledger to the 201 acknowledged writes. The 92 successful pings agreed with that history. The gap across the outage is unknown because the client stopped before service resumed.

This incident used an earlier build. The current CLI rejects runc 1.1 during preflight, and still verifies effective memory limits after restore. The first Debian pair completed 17 subsequent moves after changing only runc in the runtime stack. The fresh pair used [Docker's Debian packages](https://docs.docker.com/engine/install/debian/) with the same runc binary and no manual override.

## Controller interruption

We stopped the disposable controller process during four live Compose moves with automatic recovery enabled. Both hosts stayed up. The recovery guard checked the durable ownership decision. All 579 writes passed, with all five process tokens, mounted files and ledger sequences preserved. Every interruption exceeded the timing goal.

| Fedora pair | Interruption | Restore | Owner after recovery | Hold | Client gap |
| --- | --- | --- | --- | ---: | ---: |
| First | Restoring | Standard | A | 3,684 ms | 3,687 ms |
| First | Restoring | Local paging | A | 3,915 ms | 3,916 ms |
| Fresh | Restoring | Local paging | A | 4,608 ms | 4,615 ms |
| Fresh | Committing | Local paging | B | 1,083 ms | 1,082 ms |

On the fresh pair we also linked snapshots across the two preceding moves, both interruptions and the subsequent B → A move. That last move held traffic for 708 ms. These are controller-process recovery tests. They require access to both machines.

## All attempts and data checks

Across development and verification, **153 of 164 attempted moves committed** in 92 client runs. The 11 rollbacks comprise the Debian failure, three interrupted restores, two Multipath TCP failures, two deliberate 1 ms residual targets and three other admission refusals. One of those was the original Ubuntu SQLite run, where the estimate reached 1,001 ms after drain. It released traffic without stopping the app.

| CSV platform | Moves / attempts | Verified writes | Verified pings | Registry requests | Failed requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| `ubuntu` | 33 / 34 | 7,854 | 3,235 | — | 0 |
| `debian` | 17 / 19 | 3,926 | 1,377 | — | 130 |
| `fedora` | 27 / 30 | 8,638 | 4,293 | — | 0 |
| `ubuntu-rc` | 28 / 30 | 5,562 | 2,524 | 531 | 0 |
| `debian-rc` | 22 / 23 | 4,470 | 2,117 | 568 | 0 |
| `fedora-rc` | 26 / 28 | 5,372 | 2,251 | 435 | 0 |
| **Total** | **153 / 164** | **35,822** | **15,797** | **1,534** | **130** |

The first pairs were used to diagnose compatibility, then each distribution got a clean pair. The original [`afdd83c`](https://github.com/Blueteam-au/cMotion/commit/afdd83c522355e02269364483a9f08396c2fd7f9) and intermediate builds are retained in the results. Setup, bootstrap, health checks, rejected preflights, planned maintenance and manual recovery commands are outside the move counts.

- Join each client or Registry row to the move rows by `platform` and `trial`. `move` is the one-based order within that trace. `under_1s` checks timing and request errors independently of `commits`. Empty fields indicate an absent stage or unavailable measurement.
- `final_cli=1` selects the published binary. Its Linux amd64 SHA-256 is `664a1bd0a93ba766b5a610e4c3053c4048a0f9fe663895bc97a8286aa74d1dc4`. This includes all of `debian-rc` and `fedora-rc` and six `ubuntu-rc` runs, `oci04`, `oci05`, `pocket05`, `pocket06`, `fast02` and `sqlfast02`. Exclude rows with `guard_phase` for the opening figures. Including the deliberate interruptions, this build committed 58 of 61 attempts with zero request errors.
- `eager` uses standard restore. `local-paging` selects the patched runtime. `stage_stopped` records the stopped-task barrier, enabled for Compose and for all the fresh-pair runs. The admission policy used `balanced` with a 999 ms ceiling and a 50 ms residual target unless noted.
- The [single-container client](../tests/live/check.py) replayed response sequences, RAM and file offsets. We [audited complete ledgers](../tests/live/audit.py) across consecutive runs, including refusals. `demo` has 1 GiB of random memory and a 64 MiB payload. `bulk` has 2 GiB and a 1 GiB payload. Each write changes 64 KiB of RAM and syncs a 4 KiB record. `sqlmap` and `sqlring` exercise 1 GiB and 256 MiB SQLite variants with full synchronous writes and integrity checks.
- Names in the CSV are deployment keys. `bulkqueue` was a separate 1 GiB ledger here. Ubuntu's `sqlqueue` was a second `sqlmap`. Fedora's `fresh01` and `fresh02` used spare keys `sqlqueue` and `sqlite` for independent copies of `bulk`.
- [`pocket`](../tests/live/compose.md) is one API and four workers with 128 MiB of random memory and a 16 MiB dirty ring per worker. We checked three named volumes and two bind mounts, process identities and internal DNS. On the first Ubuntu pair, `pocket03` initially failed the verifier after a planned cold start. The ledger resumed at sequence 296 with an empty RAM ring. We replayed the original rows using that verified boundary. The fixture now records the boundary explicitly.

### Test environment

The six pairs ran sequentially in `us-east-1a`. Each On-Demand `m7i.2xlarge` had eight vCPUs, Intel Xeon Platinum 8488C, 32 GiB of memory, a 40 GiB encrypted gp3 disk at 3,000 IOPS and 125 MiB/s, and a 12 GiB `noswap` tmpfs for checkpoints. A ran the controller and HAProxy. B ran the client through A's private address. Both used rootful Docker, systemd cgroup v2 and private ext4 filesystems. Transfers used SSH, full disk scans and destination readback. There was no link shaping. All six pairs and their temporary resources were removed.
