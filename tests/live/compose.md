# Compose acceptance procedure

For a five-service `pocket` round trip on Ubuntu, Debian or Fedora, see [Linux host setup](linux.md#render-and-run). The full procedure below uses NixOS.

Use the two disposable hosts, restricted network, SSH configuration and guest flake described in [Prepare the lab](README.md#prepare-the-lab). The five-service projects have a diskless API, two workers with named volumes, one with a host bind mount, and one with both kinds of storage. The test drives writes from B through a test-only HAProxy on A. The project is a new deployment. Never run this procedure on hosts with existing workloads.

## Provision and render

For `pocket`, the usual lab settings suffice. For `atlas`, match the [large qualification](../../docs/compose-validation.md) with 32 vCPUs, 256 GiB RAM and 640 GiB of fast encrypted storage per host. Give `/var/lib/c4-migrate` room for the five 64 GiB sparse disks plus a retained generation. The host module defines five restore slots. For the large test, add this setting to the `key.nix` module on **each** host while retaining its original worker settings.

```nix
{ lib, ... }: {
  services.cmotion.stagingMiB = lib.mkForce 155648;
}
```

On the workstation, use a clean cMotion-testing checkout with Docker Compose v2, Go and Python 3.11+. Use the same source revision or `CMOTION_SRC` override as the guest tree. Change the private addresses and keep the same source files for the duration of the test. The scripts are part of the configuration fingerprint.

```sh
make build
python3 -B tests/live/stack_config.py atlas > atlas.json
./bin/cmotion compose atlas.json > atlas-workload.json
for node in a b; do
  python3 -B tests/live/stack_config.py "$node" 10.42.0.11 10.42.0.12 > "$node.json"
done
```

The first two rendering commands show the input and resolved mapping for one project. The loop renders the complete host configurations including `pocket` and `atlas`. To include a second full-size project on fresh storage, add `--second-large` to the command inside the loop on both nodes. This also reserves ports 8082 and 18082 for `atlas2`. Bootstrap only one large project at a time.

Copy each host's JSON into its guest tree as `tests/live/config.json`. Rebuild and install the scripts as described in the main lab procedure. On both guests use the following pull command for the shared image.

```sh
docker pull "$(jq -r .workloads.pocket.compose.services.api.image /etc/c4-migrate/config.json)"
cmotion validate
criu check
criu check --feature mem_dirty_track
```

## Run and verify

On A, start the lab ingress and bootstrap the small project.

```sh
cd /root/lab
python3 proxy.py
cmotion bootstrap pocket a
cmotion health pocket
```

To check early admission, run `docker exec --detach c4m-app-pocket.api sleep 15` on A and immediately run `cmotion check pocket b`. It should refuse the extra process before a transaction starts. Once the temporary process exits, repeat the check and expect success. The worker repeats the process check immediately before holding traffic.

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

On A bootstrap the large project with `cmotion bootstrap atlas a`. The initial allocation touches 64 GiB of anonymous RAM and writes 80 GiB of random files. Allow several minutes. Run the following from the workstation. Use `atlas2` throughout if testing the second deployment.

```sh
python3 -B tests/live/stack_check.py atlas --output .local/full-ab
python3 -B tests/live/stack_check.py atlas --previous .local/full-ab --output .local/full-ba
python3 -B tests/live/stack_check.py atlas --previous .local/full-ba --output .local/stream-ab --disk-verification stream
python3 -B tests/live/stack_check.py atlas --previous .local/stream-ab --output .local/stream-ba --disk-verification stream
python3 -B tests/live/stack_report.py --continuous .local/full-ab .local/full-ba .local/stream-ab .local/stream-ba > runs.csv
```

The checker requires **under 1,000 ms** for every request, every gap between completed writes during the entire job and each measured hold through activation. A deliberate crash can exceed this budget. The checker writes the integrity audit before reporting a timing miss. To reproduce historical recovery scenarios with their longer acceptance threshold, pass `--budget 5000` explicitly. The checker compares before and after snapshots, validates the live route, inspects every container, checks resident anonymous memory, confirms the Docker DNS port and verifies the mounted data independently. The offline report accepts committed moves only. Keep raw traces private.

For adjacent runs without intervening writes, `--previous` replays the earlier trace and reuses its final full audit as the next baseline. It checks the live generation, process identities, sequence and offsets first. Omit the flag for an independent source scan. Every destination gets the same full audit, including in `stream` mode. The audit runs outside the migration timer.

## Higher write rate

Add `--churn` to both node rendering commands at setup and allow TCP 8083 and 18083 **only within the pair**. Stop the other large project first. On A run `cmotion bootstrap churn a`. This project allocates another 512 MiB for each worker's mutable ring alongside its 16 GiB random payload. It uses 1 GiB of random file data on each of five 8 GiB managed disks. Each operation overwrites 2 MiB per worker and appends 64 KiB per mount. The client, controller and independent verifier are otherwise the same.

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

This lab-only helper requires Linux [`process_madvise`](https://man7.org/linux/man-pages/man2/process_madvise.2.html) with [`MADV_COLLAPSE`](https://man7.org/linux/man-pages/man2/madvise.2.html) support. It selects exactly one fully resident, anonymous, private, huge-page-advised region per test worker. It leaves the mutable ring and host-wide policy alone. Promotion consumes memory bandwidth and may block or fail under pressure. Use the helper only with automatic preparation disabled.

The `--expect-capacity` negative test requires a workload that exhausts staging headroom during the first incremental pre-dump. It verifies that the baseline was the only completed RAM transfer, that cMotion kept traffic on the source and that the data survived. A move that converges successfully fails this negative test.

To size this case on a separate test deployment, choose a staging capacity between the baseline plus one final reserve and that same amount plus the first incremental RAM layer. For example, a 67,650 MiB baseline, 74,496 MiB reserve and 2,050 MiB first delta suggest roughly 143,000 MiB of staging. Allow for other staging users, tracking metadata and measurement variance. Keep physical RAM unchanged. Run `python3 -B tests/live/stack_check.py churn --output .local/churn-capacity --expect-capacity` and inspect the refusal receipt. Restore ample capacity before qualifying successful moves.

After collecting receipts, stop each active project on A with `cmotion stop PROJECT SIGINT` and destroy the disposable resources.

## Combined migration policy

For a fresh lab with all controls enabled, use this rendering loop in place of the first one. Install the same build on both hosts and use the new hook, HAProxy template and Lua gate together. Start a fresh lab proxy so its configuration includes the pacing variable. The numbers are examples for qualification.

```sh
make build
for node in a b; do
  python3 -B tests/live/stack_config.py "$node" 10.42.0.11 10.42.0.12 \
    --prepare-huge --auto-recover --forecast-lead-ms 75 --profile availability \
    --pace-delay-ms 50 --pace-max-delay-ms 250 --pace-lease-ms 30000 > "$node.json"
done
```

For a pair of 32 GiB guests, add `--compact` to both render commands and set
`services.cmotion.stagingMiB = lib.mkForce 24576;` in each guest's `key.nix`.
Use at least 128 GiB of storage per host for a long series. Each large worker has a
1 GiB stable region, a 2 GiB memory limit and 256 MiB of payload per 8 GiB disk.
The high-write projects keep their 512 MiB rings, 2 MiB updates and 64 KiB records.
`pocket` gets 2 GiB disks for longer ledger histories. The generator derives the
huge-page selection from the rendered worker sizes. Monitor free space before
repeating a long series, as every acknowledged write grows every ledger.

For the 850 Mbit/s pressure test, add `--constrained-churn` on both hosts. This
includes `churn` with 256 MiB of stable RAM and a 1,280 MiB limit per worker,
plus 64 MiB of initial payload per 8 GiB disk. Each acknowledged write still
dirties 8 MiB across four workers and appends 320 KiB across five mounts.
The 2 GiB dirty ring stays the same size. The option also applies to
`churn2` when selected. It leaves `huge`, `atlas` and `pocket` unchanged.

After provisioning and bootstrapping `pocket`, run the first four commands below. With `autoRecover` enabled, the harness kills its own controller after observing the stopped receivers, polls status and requires the guard's matching rollback receipt. The writer and full audit must still pass. After provisioning and bootstrapping `huge`, run the remaining commands. The first move can find huge pages already present. The reverse move exercises preparation after restore.

```sh
python3 -B tests/live/stack_check.py pocket --output .local/guard-normal
python3 -B tests/live/stack_check.py pocket --output .local/guard-kill --interrupt-staged
python3 -B tests/live/stack_check.py pocket --output .local/guard-activation --drop-activate
python3 -B tests/live/stack_check.py pocket --output .local/guard-rollback-ack --interrupt-staged --drop-activate
python3 -B tests/live/stack_check.py huge --output .local/combined-ab
python3 -B tests/live/stack_check.py huge --previous .local/combined-ab --output .local/combined-ba
python3 -B tests/live/stack_report.py --continuous .local/combined-ab .local/combined-ba
```

The lab defaults to the availability profile, with a 100 ms residual target, 500 ms preferred total and 999 ms admission ceiling. Use `--profile maintenance` to test the 200 ms residual target on a constrained link. To isolate pacing, omit all three pacing flags and keep `--max-in-flight 32 --max-latency-ms 350`. With `--pace-delay-ms` alone the controller uses the previous single leased round. The [hook contract](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md#handoff-contract) specifies lease and observation semantics.

To reproduce the 850 Mbit/s timing policy, render both hosts with `--profile maintenance --target-delta-ms 300 --overhead-ms 475` in place of `--profile availability`. Keep `--forecast-lead-ms 75` and the progressive lease options. Compare with and without `--compress-final-memory`. The same arguments work with `config.py` for standalone containers. These are configuration options. A one-off `move` command may only tighten explicit limits.

For a recovery check under sustained churn, run `stack_check.py churn --interrupt-phase paced` with the usual `--config` and a fresh `--output`. Use the guard and a progressive lease that lasts beyond one live pass. The harness waits for a completed paced round, confirms an active lease on the lab proxy and kills only the controller child it started. The guard must preserve the source, clear the lease explicitly and finish without a hold. A run that never reached pacing fails this check.

Inspect `hold_to_activate_ms`, `final_transfer_ms`, `pace_delays_ms` and the full client trace. Compare `worker_prepare_ms`, measured backing, each stop offset, projected and actual final bytes and maximum client gaps. Worker preparation is included in whole-job time. A blank `paced_round` means the workload did not reach the sustained-churn trigger. For a controlled comparison, repeat both directions with `--huge-pages` in place of `--prepare-huge`, then vary one policy setting at a time. Keep readback enabled.

With a guard, the activation fault records three acknowledged writes on the committed target before the hook drops its reply. The harness waits for guarded completion. In the combined rollback fault the guard itself loses the source activation acknowledgement. The harness verifies writes under the durable rollback decision and explicitly retries recovery. Both cases check the client trace against the independent audit.

To test each durable transition, keep `--auto-recover` enabled on the pair.
Run this loop from the workstation after the small project has started.
It interrupts only the checker’s child controller. The checker requires a
matching guard receipt and audits the live owner after every interruption.

```sh
for phase in preparing holding stopping stopped restoring committing cleaning; do
  python3 -B tests/live/stack_check.py pocket --interrupt-phase "$phase" \
    --output ".local/interrupt-$phase" || break
done
```

The `preparing` case waits for a completed live pass. Through `restoring`,
the source must retain ownership. Use `--interrupt-staged` for the separate
stopped-process witness. At `committing` and `cleaning`, the target must
remain the owner. Check the client trace for exactly one route change in
those two cases and zero for each rollback.

If a move unexpectedly rolls back, check the terminal error and receipt.
For a forecast refusal, the last live sample can say `cutover` while
`finalForecast` exceeds the budget after readiness. The checker captures
the resulting owner and data audit and still exits unsuccessfully for an
unexpected result. Count refusals separately when reporting latency.

For deliberate delay use a separate run with `--auto-recover` omitted. For example, `python3 -B tests/live/stack_check.py pocket --interrupt-staged --recovery-delay-ms 500 --output .local/delayed` adds half a second before manual recovery. Record budget violations and client failures separately. Do not increase the client budget to hide them.
