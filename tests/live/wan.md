# One-way WAN test

Use the [disposable two-host lab](README.md) with a private routed link or an encrypted tunnel. Keep the controller, HAProxy ingress and test client on A. Use a fresh single-container service for each successful crossing. The pipeline requires the source on the controller host and ordinary restore. It cannot move a project or perform the return trip. Keep the worker restriction and host-key verification in place. Restrict B's lab ports to A.

Render both configurations using the same revision and replace the two addresses with private peer addresses. The example reserves 400 ms for fixed work and 50 ms for drain. The residual target includes the measured receiver round trip. The full estimate includes a 25% transfer margin and must still fit 999 ms.

```sh
python3 tests/live/config.py "$NODE" 10.242.99.1 10.242.99.2 128 256 \
  --sqlite --sqlmap --sqlring --sqlqueue --bulk --wan-pipeline --auto-recover --compress-final-memory \
  --max-latency-ms 350 --max-in-flight 32 --target-delta-ms 415 > tests/live/config.json
```

For the optional warm connection test, run the following from /root/lab on B first, then A, in place of proxy.py. Start with no previous lab proxy or configuration for that service in /run.

```sh
python3 wan_proxy.py demo
```

A keeps the regular hold gate and routes the remote backend over HTTP/2 to B's lab proxy. A loopback-only warm-up frontend can request just /_warm, which B answers locally without contacting the application. This removes a fresh intercontinental TCP handshake from the first request. The tunnel still adds a request round trip after activation. No request retries are configured. On A run

```sh
cmotion bootstrap demo a
cmotion health demo
cmotion check demo b
curl -fsS -o /dev/null -w '%{http_code} %{time_total}\n' http://127.0.0.1:18080/_warm
```

From the workstation run

```sh
python3 -B tests/live/check.py demo.json.gz 1 10 --workload demo --client-node a --ssh-config lab.conf
```

Count a refusal separately. Check the entire trace against the default strict 1,000 ms threshold. Retain all traces in order and run audit.py across them if the same service is retried. The controller budget excludes the downstream network trip and the interval between client requests. A passing hold alone does not qualify a move.

The `sqlite` and `sqlmap` fixtures both keep a SQLite connection open with full synchronous writes. The latter puts the stable random payload in a private anonymous mapping with `MADV_NOHUGEPAGE` to separate it from other allocations. It uses port 8083 and warm-up port 18083. The ordinary SQLite fixture uses 8081 and 18081. A change to the embedded script changes the workload fingerprint. Use fresh lab workloads when changing revisions.

For the 2 GiB `bulk` fixture on 8082, add `--long-baseline` when rendering the configuration to allow 550 seconds and 16 rounds. This only changes live pre-copy limits. The 999 ms ceiling still applies. The lab client stops after 600 seconds, so check throughput before beginning a large transfer.

## Measuring transport limits

For a controlled comparison, keep a run with stock settings. On the disposable pair only, the following temporary kernel settings allowed TCP to auto-tune up to 128 MiB in each direction. These are maximums, not per-connection reservations.

```sh
sysctl -w net.core.rmem_max=134217728 net.core.wmem_max=134217728 \
  net.ipv4.tcp_wmem="4096 16384 134217728" net.ipv4.tcp_rmem="4096 131072 134217728"
```

A separate, optional receiver experiment uses [wan-window.nix](wan-window.nix). On B only, add `./tests/live/wan-window.nix` to the guest flake's modules list before building. This rebuilds the lab SSH server with a 32 MiB session window. It affects every SSH session on the guest and increases possible buffering. Use an isolated receiver with console access. Do not apply this test module to a shared SSH service. The substitution fails if the pinned source no longer matches. Verify the running sshd package and use fresh connections. At 250 ms RTT the original 2 MiB window allows roughly 8.4 MB/s before overhead. A larger window removes that ceiling but does not guarantee bandwidth.

## SQLite variants

Add `--sqlring` and `--sqlqueue` to render separate workloads on 8084 and 8085. Both isolate the 8 MiB writable ring as well as the stable region from ordinary heap allocations. Both request a 256 KiB SQLite page cache. Neither changes the journal mode or synchronous setting. Run wan_proxy.py with the corresponding workload name on each host. Warm on A using port 18084 or 18085. The sqlqueue and bulkqueue proxies load wan_gate.lua. It spaces the release of waiting requests by arrival rank in 6 ms increments up to 250 ms, rechecking the route after each wait. This is a scheduling preference, not an ordering guarantee. Keep the test proxy single-threaded.


For a second 2 GiB test with the same release scheduling, use `--bulkqueue` and warm-up port 18086. Permit TCP 18086 only from A on B's private tunnel interface. This extra port is closed by the standard guest firewall. The destination proxy connects to the local application on 8086. Record any TCP congestion-control or initial-window changes separately.

## Direct TCP comparison inside WireGuard

To keep direct TCP fixed while changing when the source exits, use the [frozen-source procedure](freeze.md).

Use the [paired test results](../../docs/transport-validation.md) as a reference. This is an isolated lab experiment with synthetic data and a patched binary. The normal cMotion build still uses SSH. Neither the patch nor the worker protocol supplies transport encryption. Keep WireGuard enabled, pin both peer keys and use a single /32 per peer on wg0. Never expose the worker port to a public or shared network.

1. At the root of the generated [guest tree](README.md#prepare-the-lab) on **both** hosts, run `patch -d cmotion -p1 < tests/live/direct.patch` before building. Keep the restricted SSH worker usable for control and recovery. Use the 32 MiB SSH module on B and install all the lab Python, Lua and proxy files as in the [guest instructions](README.md).
2. On B permit TCP 19090 and the proxy ports 18080 through 18097 only from A via wg0. Keep the EC2 security groups restricted to the operator and the peer WireGuard endpoint. The two hosts need sufficient room for the applications, snapshots and live images. The measured guests each used 32 GiB of RAM, a 64 GiB root disk and a 24 GiB staging limit.
3. Render the following configuration on each guest before activation. Set NODE to a or b. Use the same two private addresses on both.

```sh
python3 -B tests/live/config.py "$NODE" 10.242.99.1 10.242.99.2 512 1024 \
  --wan-pipeline --transport-pairs --auto-recover --long-baseline \
  --compress-final-memory --target-delta-ms 380 --max-latency-ms 350 \
  --max-in-flight 32 >tests/live/config.json
```

Use the TCP buffer settings above, BBR on A and an initial congestion window of 32 segments on each peer route. Check the effective routes and addresses with `ip -j route get`. Confirm the same kernel, worker binary and image digest on both guests. Use a fresh copy of the lab for another series.

For each name in the table, start `python3 -B wan_proxy.py "$name"` in /root/lab on B and then A. All paired tests use the same queued release gate. Run one name at a time from the workstation, substituting its actual name and a unique alphanumeric label. The SSH configuration must define a and b and have both host keys pinned.

```sh
name=demo
label=l1
ssh -F lab.conf a "cmotion bootstrap $name a && cmotion health $name && cmotion check $name b"
python3 -B tests/live/transport.py lab.conf "$name" "$label" --rate 20
```

| Workload | Names in order | Transports in order |
|---|---|---|
| File ledger, 512 MiB | demo, ledger2, ledger3, ledger4 | SSH, direct, direct, SSH |
| SQLite, 512 MiB | db1, db2, db3, db4 | direct, SSH, SSH, direct |
| File ledger, 2 GiB | bulk, bulkqueue | direct, SSH |
| File ledger with a 2 GiB huge-page region | pages1, pages2 | SSH, direct |
| SQLite with high-entropy writes | entropy1, entropy2 | direct, SSH |
| Same writes with a 512 MiB huge-page region | entropy3, entropy4, entropy5, entropy6 | SSH, direct, direct, SSH |

The huge-page variants request transparent huge pages for their stable anonymous mapping only. Check the region and full coverage in the job's `hugePages` receipt. The ordinary SQLite tests use a split layout and a 256 KiB cache. High-entropy variants derive a unique 64 KiB block from each state and write its first 4 KiB to SQLite. The verifier regenerates both regions. Every SQLite variant uses a full synchronous rollback journal.

The operator warms the HTTP/2 hop for both modes and runs the client on A. For direct mode it also starts a one-connection listener on B and distributes a fresh 32-byte ticket over administrative SSH. The receiver binds to B's private address and wg0, checks the peer and consumes the ticket before handing the socket to the worker. The controller consumes its local copy on the first dial. There is no permanent listener. The one-shot connection cannot handle a second dial for recovery. After a failure check for an active transaction and use the regular SSH recovery path with the lab environment variable unset.

The runner saves the full trace, job status, log and summary beside the SSH configuration. Compare `baseline_MBps`, `job_with_setup_s` and `worstTotalMs`. The overall harness time also includes state checks and the observation period. Review the durable owner and trace after each run. A budget miss can return a nonzero exit after a successful commit. Do not bootstrap the same workload again. Replay saved traces with `python3 -B tests/live/check.py l1.json.gz`. After checking all owners and final states, terminate both guests and remove temporary keys and access rules.
