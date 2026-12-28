# Compose acceptance procedure

Use the two disposable hosts, restricted network, SSH configuration and guest flake described in [Prepare the lab](README.md#prepare-the-lab). The five-service projects have a diskless API, two workers with named volumes, one with a host bind mount, and one with both kinds of storage. The test drives writes from B through a test-only HAProxy on A. The project is a new deployment. Never run this procedure on hosts with existing workloads.

## Provision and render

For `pocket`, the usual lab settings suffice. For `atlas`, match the [large qualification](../../docs/compose-validation.md) with 32 vCPUs, 256 GiB RAM and 640 GiB of fast encrypted storage per host. Give `/var/lib/c4-migrate` room for the five 64 GiB sparse disks plus a retained generation. The host module defines five restore slots. For the large test, add this setting to the `key.nix` module on **each** host while retaining its original worker settings.

```nix
{ lib, ... }: {
  services.c4-migrate.stagingMiB = lib.mkForce 155648;
}
```

On the workstation, use a clean checkout with Docker Compose v2, Go and Python 3.11+. Change the private addresses and keep the same source files for the duration of the test. The scripts are part of the configuration fingerprint.

```sh
make build
python3 -B tests/live/stack_config.py atlas > atlas.json
./c4-migrate compose atlas.json > atlas-workload.json
for node in a b; do
  python3 -B tests/live/stack_config.py "$node" 10.42.0.11 10.42.0.12 > "$node.json"
done
```

The first two rendering commands show the input and resolved mapping for one project. The loop renders the complete host configurations including `pocket` and `atlas`. To include a second full-size project on fresh storage, add `--second-large` to the command inside the loop on both nodes. This also reserves ports 8082 and 18082 for `atlas2`. Bootstrap only one large project at a time.

Copy each host's JSON into its guest tree as `tests/live/config.json`. Rebuild and install the scripts as described in the main lab procedure. On both guests use the following pull command for the shared image.

```sh
docker pull "$(jq -r .workloads.pocket.compose.services.api.image /etc/c4-migrate/config.json)"
c4-migrate validate
criu check
criu check --feature mem_dirty_track
```

## Run and verify

On A, start the lab ingress and bootstrap the small project.

```sh
cd /root/lab
python3 proxy.py
c4-migrate bootstrap pocket a
c4-migrate health pocket
```

To check early admission, run `docker exec --detach c4m-app-pocket.api sleep 15` on A and immediately run `c4-migrate check pocket b`. It should refuse the extra process before a transaction starts. Once the temporary process exits, repeat the check and expect success. The worker repeats the process check immediately before holding traffic.

From the repository root on the workstation run the success, recovery and refusal checks in order. Each requires a new private output directory. The ignored `.local/` directory keeps raw receipts and process identifiers out of commits. Use `--config path` if your SSH aliases are outside `lab.conf`.

```sh
umask 077
python3 -B tests/live/stack_check.py pocket --output .local/test-move
python3 -B tests/live/stack_check.py pocket --output .local/test-staged --interrupt-staged
python3 -B tests/live/stack_check.py pocket --output .local/test-stall --delta-ms 1 --rollback
python3 -B tests/live/stack_check.py pocket --output .local/test-activation --drop-activate
python3 -B tests/live/stack_check.py pocket --output .local/test-rollback-activation --interrupt-staged --drop-activate
```

The interruption test deliberately kills its own controller after observing all five stopped processes and uses `recover`. It requires the original owner and zero route changes. The third test expects an explicit refusal before ingress closes. A different host pair may reach 1 ms. The fourth loses the ingress acknowledgement after activation. It observes at least three more client writes to the committed owner before running `recover` and checks those writes afterward. In all cases inspect the journal and finish recovery before continuing. A cold start loses the in-memory ring, so start the verification series from a fresh bootstrap.

The last test combines controller interruption with loss of the rollback activation acknowledgement. The hook has reopened the source. The checker requires the `reverting` decision, three or more new client writes to that owner, successful recovery and the original process and storage state plus every new operation. With local paging enabled this exercises recovery while the source may still be faulting in pages.

On A bootstrap the large project with `c4-migrate bootstrap atlas a`. The initial allocation touches 64 GiB of anonymous RAM and writes 80 GiB of random files. Allow several minutes. Run the following from the workstation. Use `atlas2` throughout if testing the second deployment.

```sh
python3 -B tests/live/stack_check.py atlas --output .local/full-ab
python3 -B tests/live/stack_check.py atlas --previous .local/full-ab --output .local/full-ba
python3 -B tests/live/stack_check.py atlas --previous .local/full-ba --output .local/stream-ab --disk-verification stream
python3 -B tests/live/stack_check.py atlas --previous .local/stream-ab --output .local/stream-ba --disk-verification stream
python3 -B tests/live/stack_report.py --continuous .local/full-ab .local/full-ba .local/stream-ab .local/stream-ba > runs.csv
```

The default budget is 5,000 ms for both request latency and gaps between completed writes, including pre-copy. The checker compares before and after snapshots, validates the live route, inspects every container, checks resident anonymous memory, confirms the Docker DNS port and verifies the mounted data independently. The offline report accepts committed moves only. Keep raw traces private.

For adjacent runs without intervening writes, `--previous` replays the earlier trace and reuses its final full audit as the next baseline. It checks the live generation, process identities, sequence and offsets first. Omit the flag for an independent source scan. Every destination gets the same full audit, including in `stream` mode. The audit runs outside the migration timer.

## Higher write rate

Add `--churn` to both node rendering commands at setup and allow TCP 8083 and 18083 **only within the pair**. Stop the other large project first. On A run `c4-migrate bootstrap churn a`. This project allocates another 512 MiB for each worker's mutable ring alongside its 16 GiB random payload. It uses 1 GiB of random file data on each of five 8 GiB managed disks. Each operation overwrites 2 MiB per worker and appends 64 KiB per mount. The client, controller and independent verifier are otherwise the same.

```sh
python3 -B tests/live/stack_check.py churn --output .local/churn-ab
python3 -B tests/live/stack_check.py churn --previous .local/churn-ab --output .local/churn-ba
python3 -B tests/live/stack_check.py churn --previous .local/churn-ba --output .local/churn-fault --interrupt-staged
python3 -B tests/live/stack_check.py churn --output .local/churn-rollback-activation --interrupt-staged --drop-activate
```

To compare the same workload on fresh storage, add `--second-churn` to both rendering commands for `churn2` (8085 and 18085). To request transparent huge pages on just the four stable 16 GiB allocations, use `--huge-pages` for `huge` (8084 and 18084). Use the appropriate name in place of `churn` throughout. Record the host's transparent huge page policy and inspect `huge-pages.json` for actual anonymous huge page use before and after each restore. A successful advisory call does not guarantee backing by huge pages.

To measure the effect of preparing the same four allocations again after a restore, run the following series on `huge`. Use fresh output directories. The first two moves establish the initial and restored backing. The last two request synchronous huge-page promotion in 32 MiB windows while client writes are running. The separate `collapse_ms` column records preparation time outside the controller job. The maximum client gap includes the entire operation.

```sh
python3 -B tests/live/stack_check.py huge --output .local/huge-ab
python3 -B tests/live/stack_check.py huge --previous .local/huge-ab --output .local/huge-ba
python3 -B tests/live/stack_check.py huge --previous .local/huge-ba --output .local/prepared-ab --collapse
python3 -B tests/live/stack_check.py huge --previous .local/prepared-ab --output .local/prepared-ba --collapse
```

This lab-only option requires Linux [`process_madvise`](https://man7.org/linux/man-pages/man2/process_madvise.2.html) with [`MADV_COLLAPSE`](https://man7.org/linux/man-pages/man2/madvise.2.html) support. It selects exactly one fully resident, anonymous, private, huge-page-advised region per test worker. It leaves the mutable ring and host-wide policy alone. Promotion consumes memory bandwidth and may block or fail under pressure. No production migration command changes application page sizes.

The `--expect-capacity` negative test requires a workload that exhausts staging headroom during the first incremental pre-dump. It verifies that the baseline was the only completed RAM transfer, that C4 kept traffic on the source and that the data survived. A move that converges successfully fails this negative test.

To size this case on a separate test deployment, choose a staging capacity between the baseline plus one final reserve and that same amount plus the first incremental RAM layer. For example, a 67,650 MiB baseline, 74,496 MiB reserve and 2,050 MiB first delta suggest roughly 143,000 MiB of staging. Allow for other staging users, tracking metadata and measurement variance. Keep physical RAM unchanged. Run `python3 -B tests/live/stack_check.py churn --output .local/churn-capacity --expect-capacity` and inspect the refusal receipt. Restore ample capacity before qualifying successful moves.

After collecting receipts, stop each active project on A with `c4-migrate stop PROJECT SIGINT` and destroy the disposable resources.
