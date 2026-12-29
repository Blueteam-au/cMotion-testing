# Local migration benchmarks

These tests isolate CPU, memory and local I/O costs. For client-visible gaps during live moves, see the [two-host trials](validation.md) and [Compose trials](compose-validation.md).

## Transfer results

The comparison starts at `6abcca3`, which already includes sparse scans and overlapping reads and hashes. The updated revision is `80aa7a6`. Times are medians of five batches per build in alternating order on Linux ARM64 in Docker, using Go 1.26.1, ten logical CPUs and tmpfs. Each batch used a 400 ms benchmark target. The baseline used the same workloads with calls adapted to the earlier function signatures.

| Operation | Before | After |
| --- | ---: | ---: |
| Parse 16,384 dm-era records, first report | 12.28 ms | 0.733 ms |
| Parse 16,384 dm-era records, subsequent report | 12.28 ms | 0.703 ms |
| Parse 16 dm-era records, first report | 32.6 µs | 20.9 µs |
| Parse 16 dm-era records, subsequent report | 32.6 µs | 1.45 µs |
| Send 128 checkpoint files of 16 KiB each to a discard writer | 2.35 ms | 1.68 ms |
| Send one 64 MiB page image to a discard writer | 35.65 ms | 36.51 ms |
| Relay 32 MiB in 64 KiB frames through two OS pipes | 23.50 ms | 19.79 ms |
| Receive and verify a single 64 KiB disk update | 111 µs | 115 µs |
| Receive and verify a 4 MiB disk update | 4.80 ms | 3.39 ms |
| Receive and verify a 64 MiB disk update | 95.46 ms | 68.57 ms |
| Reread portion of that 64 MiB update | 39.26 ms | 15.28 ms |

The dm-era input alternates single blocks and ranges on a 65,536-block map. The first report includes allocation. Subsequent reports reuse the map after clearing it. The benchmark excludes the external tracker command. Other valid XML layouts use the general decoder. The relay test includes pipe backpressure and excludes SSH. The incremental disk test replays valid frames into an existing tracked image, including checksum verification, synchronization and rereads. Reread time is included in the receive total.

Small differences varied across runs. The large page image and single-block update showed no consistent speedup. The results give no overall migration multiplier or downtime guarantee.

## Reproduce

Run from the root of cMotion-testing on Linux with a local temporary directory. Select a working tree by exporting `CMOTION_SRC` or use the locked revision. Use the same filesystem, CPU allocation and Go toolchain for both builds. Set `TMPDIR` to a suitable tmpfs to isolate the transfer code from storage latency.

```sh
python3 -B tools/cmotion.py test -run '^$' -bench '^Benchmark(ChangedBlocks|SendImages|ImagePipe|Relay|WorkerPipes|DiskStream|DiskDelta)$' -benchmem -benchtime=400ms -count=5
```

For disk size and allocation sensitivity, these benchmarks cover dense and sparse files, idle passes and different counts of tracked blocks. The largest sparse fixture has 64 GiB of logical capacity. Use a filesystem that supports sparse files.

```sh
python3 -B tools/cmotion.py test -run '^$' -bench '^Benchmark(DenseDiskScan|FullDiskFinal|IdleTrackedPass|TrackedFinal)$' -benchmem -count=5
```
