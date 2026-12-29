# Two Linux hosts without Nix

Use **empty, disposable guests**. Start from the same x86-64 image, kernel, CPU model and package set. The [qualification report](../../docs/linux-validation.md) lists exact builds, failures and timings. These instructions use rootful Docker and systemd. The [operator guide](https://github.com/Blueteam-au/cMotion/blob/main/docs/linux.md) covers the persistent layout and SSH key restrictions.

We used 8 vCPUs, 32 GiB RAM and 40 GiB of encrypted storage per guest. Allow SSH from the operator and from A to B. Restrict the synthetic backends and HAProxy ports to the pair. For the examples below use TCP 8080, 8081, 8083, 8084 and the corresponding ports 18080, 18081, 18083, 18084. Never expose the unauthenticated lab proxy to the internet.

## Stage the CLI once

From this checkout, use a new output directory. The [runner](../../tools/cmotion.py) uses the cMotion revision in `flake.lock` unless `CMOTION_SRC` points to your local app checkout. The guests need no repository credentials.

```sh
make check build
make guest OUT="$PWD/.local/guest"
(cd .local/guest/cmotion && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -o cmotion .)
```

Use an SSH configuration named `lab.conf` with aliases `a` and `b`. Pin both host keys independently, use a dedicated admin key and disable agent forwarding. Our cloud images had an operator account with noninteractive sudo. The drivers below pass `--sudo` for that case. Omit it for root logins. This is separate from the **forced-command worker key** used by cMotion.

Copy only the staged tree to `/root/guest` on both guests. For example, on a workstation with tar and SSH, run the following after verifying those accounts and paths.

```sh
for node in a b; do
    ssh -F lab.conf "$node" sudo -n mkdir -m 700 /root/guest
    (cd .local/guest && COPYFILE_DISABLE=1 tar czf - .) |
        ssh -F lab.conf "$node" sudo -n tar --no-same-owner -xzf - -C /root/guest
done
```

## Install the host dependencies

Use the same package versions on each host. Run the guest steps as root. Keep the default security policy enabled.

### Ubuntu 24.04

```sh
apt-get update
apt-get install -y --no-install-recommends docker.io runc haproxy conntrack jq curl python3 \
  ca-certificates iproute2 e2fsprogs util-linux openssh-client iptables \
  libnet1 libprotobuf-c1 libnl-3-200 libnl-route-3-200 libbsd0 libcap2 libaio1t64 \
  libgnutls30t64 libnftables1 libselinux1 libseccomp2 libapparmor1
```

The tested archive had no CRIU candidate. Build the unmodified version once using the [CRIU build](#build-criu-431) below. Install the same executable as `/usr/local/sbin/criu` on both guests before restarting Docker.

### Debian 13

For a new lab, use [Docker's signed APT repository](https://docs.docker.com/engine/install/debian/#install-using-the-apt-repository) on a clean Debian image. After configuring the repository and updating its index, install the engine, CLI and bundled runtime together.

```sh
apt-get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io criu haproxy conntrack \
  jq curl python3 ca-certificates iproute2 e2fsprogs util-linux openssh-client iptables
```

<details>
<summary>Reproduce the separate Docker 26 experiment with an isolated runc override</summary>

Start with clean machines. Keep these hosts separate from the Docker CE pair.

```sh
apt-get update
apt-get install -y --no-install-recommends docker.io docker-cli runc criu haproxy conntrack \
  jq curl python3 ca-certificates iproute2 e2fsprogs util-linux openssh-client iptables
```

**Replace the active runc 1.1 before starting.** It restored a process outside its assigned memory limit in [the Debian test](../../docs/linux-validation.md#debian-recovery). Leave Docker, containerd and CRIU from Debian in place for this comparison.

In this disposable lab we used the runc binary from Docker's signed `containerd.io` package. Follow [Docker's Debian repository setup](https://docs.docker.com/engine/install/debian/#install-using-the-apt-repository) to configure the signing key and package source. Stop after updating the package index. Extract only runc in a fresh directory and use identical bytes on both guests. This is a lab override outside the system package manager. Maintain its updates separately or qualify a supported package set.

```sh
work=$(mktemp -d)
cd "$work"
apt-get download 'containerd.io=2.4.3-1~debian.13~trixie'
dpkg-deb -x ./containerd.io_*.deb pkg
runc_file=$(find pkg/usr -type f -name runc -print -quit)
test -n "$runc_file"
install -m 755 "$runc_file" /usr/local/sbin/runc
hash -r
runc --version
```

Require the same upgraded version in `runc --version` and the server section of `docker version`. Use `cmotion check` and a real restore on both peers. The CLI rejects the 1.1 series. Other versions still require qualification.

</details>

### Fedora 44

```sh
dnf -y install moby-engine docker-cli runc criu haproxy jq python3 iproute \
  e2fsprogs util-linux openssh-clients conntrack-tools
getenforce
```

### Build CRIU 4.3.1

This step is needed on Ubuntu and for the optional local paging experiment on any of the three distributions. The ordinary Debian and Fedora tests used packaged CRIU. For the Fedora paging build, install these build dependencies in place of the APT packages below.

```sh
dnf -y install gcc make pkgconf-pkg-config protobuf-c-devel protobuf-c-compiler \
  protobuf-compiler libnet-devel libnl3-devel libbsd-devel libcap-devel libaio-devel \
  gnutls-devel nftables-devel libselinux-devel libseccomp-devel libmnl-devel \
  protobuf-devel libuuid-devel python3-protobuf lz4-devel patch
```

On Ubuntu or Debian use the following dependencies.

```sh
apt-get install -y --no-install-recommends build-essential pkg-config libprotobuf-c-dev \
  protobuf-c-compiler protobuf-compiler libnet1-dev libnl-3-dev libnl-route-3-dev \
  libbsd-dev libcap-dev libaio-dev libgnutls28-dev libnftables-dev libselinux1-dev \
  libseccomp-dev libapparmor-dev libmnl-dev libprotobuf-dev uuid-dev python3-protobuf patch
```

On the chosen builder run the following. Stop before `make` if you plan to patch the build.

```sh
work=$(mktemp -d)
cd "$work"
curl -fLsS https://codeload.github.com/checkpoint-restore/criu/tar.gz/refs/tags/v4.3.1 -o criu.tar.gz
echo '76656dc287aa2e101141052e746cb3816314d9640b973e210505fce85fb42de2  criu.tar.gz' | sha256sum -c -
tar xzf criu.tar.gz
cd criu-4.3.1
make -j6 criu
strip criu/criu
```

For the standard Ubuntu build, install `criu/criu` as described above. For optional paging use a **fresh** extraction and the [additional steps](#optional-local-paging). Keep the stock binary available.

## Install the runtime

On each **empty** guest start Docker, then run the following as root. The procedure installs a complete daemon configuration. It stops if it sees an existing one. For persistent hosts see [Linux setup](https://github.com/Blueteam-au/cMotion/blob/main/docs/linux.md) instead. Repeat the mount step after a reboot.

```sh
set -eu
umask 077
systemctl start docker
test ! -e /etc/docker/daemon.json
test -z "$(docker ps -aq)"
cd /root/guest
install -d -m 700 /var/lib/c4-migrate /etc/c4-migrate /run/c4-migrate /root/lab
install -d -m 755 /usr/local/share/doc/cmotion /etc/docker
install -m 755 cmotion/cmotion /usr/local/bin/cmotion
install -m 644 cmotion/LICENSE cmotion/NOTICE /usr/local/share/doc/cmotion/
cp tests/live/*.py tests/live/*.lua tests/live/*.cfg /root/lab/
install -o root -g root -m 700 tests/live/handoff.py /root/lab/handoff.py
modprobe loop
mount -t tmpfs -o size=12288M,mode=0700,noswap,nosuid,nodev,noexec tmpfs /run/c4-migrate
python3 -B /root/lab/linux_runtime.py /root/standard --slots 5
install -m 600 /root/standard/daemon.json /etc/docker/daemon.json
dockerd --validate --config-file /etc/docker/daemon.json
systemctl restart docker
systemctl stop haproxy
docker version
docker info --format '{{.Driver}} {{.CgroupDriver}} {{.CgroupVersion}} {{.DefaultRuntime}} {{.ExperimentalBuild}} {{json .SecurityOptions}}'
criu check
criu check --feature mem_dirty_track
docker pull python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
```

On Fedora keep SELinux enforcing. Check for `name=selinux` in the Docker security options. Use the standard Docker container policy. cMotion uses the private mount and task labels assigned on each host.

Before running workloads, [connect the worker](https://github.com/Blueteam-au/cMotion/blob/main/docs/linux.md#connect-the-worker) with the alias `c4-b`. The worker uses root's SSH settings on A. The operator's `lab.conf` stays on the workstation.

## Render and run

Use Python 3.11+, jq, and Docker Compose v2 on the workstation. This example sets up a 1 GiB ledger, 1 GiB SQLite, 256 MiB SQLite and the five-service `pocket` project. Replace the example addresses with the two private addresses.

```sh
set -eu
umask 077
A=10.42.0.11
B=10.42.0.12
out="$PWD/.local/linux"
mkdir -m 700 "$out"
python3 -B tests/live/stack_config.py pocket > "$out/pocket.json"
./bin/cmotion compose "$out/pocket.json" > "$out/workload.json"
for node in a b; do
    python3 -B tests/live/config.py "$node" "$A" "$B" 1024 512 \
        --auto-recover --sqlmap --stage-stopped > "$out/$node-base.json"
    python3 -B tests/live/config.py "$node" "$A" "$B" 256 512 \
        --sqlring > "$out/$node-small.json"
    jq -s '.[0] * {workloads: {sqlring: .[1].workloads.sqlring, pocket: .[2].pocket}}' \
        "$out/$node-base.json" "$out/$node-small.json" "$out/workload.json" > "$out/$node.json"
    ./bin/cmotion --config "$out/$node.json" validate
    ssh -F lab.conf "$node" sudo -n tee /etc/c4-migrate/config.json < "$out/$node.json" >/dev/null
    ssh -F lab.conf "$node" sudo -n chmod 600 /etc/c4-migrate/config.json
    ssh -F lab.conf "$node" sudo -n cmotion validate
done
```

This configuration enables stopped restore for all four workloads. To reproduce an eager single-container run without that barrier, start a separate pair with just the first `config.py` command, omitting `--stage-stopped` and using its output directly. Compose requires the barrier.

Run as root on A. The proxy check exercises the actual HAProxy rules and Lua gate on temporary Unix sockets.

```sh
cd /root/lab
python3 -B proxy_check.py
python3 -B proxy.py
for name in demo sqlmap sqlring pocket; do
    cmotion bootstrap "$name" a
    cmotion health "$name"
    cmotion check "$name" b
done
```

From the workstation, run the following individually. The drivers write their evidence before returning a timing failure. A timing miss can still be a committed move. Check `cmotion status` on A before continuing. If a transaction remains active, follow [incident recovery](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md#incident-recovery).

```sh
out="$PWD/.local/linux"
python3 -B tests/live/check.py "$out/demo.json.gz" 2 40 --ssh-config lab.conf --sudo --workload demo
python3 -B tests/live/audit.py "$out/demo.json.gz"
python3 -B tests/live/check.py "$out/sqlmap.json.gz" 2 30 --ssh-config lab.conf --sudo --workload sqlmap
python3 -B tests/live/check.py "$out/sqlring.json.gz" 2 30 --ssh-config lab.conf --sudo --workload sqlring
python3 -B tests/live/stack_check.py pocket --config lab.conf --sudo --output "$out/outbound"
python3 -B tests/live/stack_check.py pocket --config lab.conf --sudo --output "$out/return" --previous "$out/outbound"
python3 -B tests/live/stack_report.py --continuous "$out/outbound" "$out/return"
```

Use new trace paths on every run. Give `audit.py` all traces for the **same** deployment in chronological order starting at sequence zero. Keep raw traces and SSH settings private. See [Compose acceptance](compose.md) for the mount, service identity, DNS and ledger checks.

## Docker Registry

Try a real [OCI chunked upload](https://github.com/opencontainers/distribution-spec/blob/main/spec.md#pushing-a-blob-in-chunks) with the official [Registry image](https://hub.docker.com/_/registry). Use only disposable storage and synthetic data. Restrict TCP 5000 and 15000 to the two guests. This registry has no authentication.

Prepare both guests as above. Before installing the two host configurations, add this entry under `workloads` in each. This keeps the published image intact and selects [ordinary TCP for the Go process](https://go.dev/doc/godebug). The default listeners blocked CRIU on Ubuntu.

```json
{
  "registry": {
    "image": "registry@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586",
    "command": ["/usr/bin/env", "GODEBUG=multipathtcp=0", "/bin/registry", "serve", "/etc/distribution/config.yml"],
    "port": 5000,
    "healthPath": "/v2/",
    "matchBody": true,
    "memoryMiB": 512,
    "volume": {"target": "/var/lib/registry", "sizeMiB": 1024}
  }
}
```

On both hosts run `cmotion validate` and `docker pull registry@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586`. On A run `python3 -B proxy.py` from `/root/lab` to add the new route, followed by `cmotion bootstrap registry a` and `cmotion check registry b`.

From the workstation, use a fresh output path for each round trip.

```sh
out="$PWD/.local/linux"
python3 -B tests/live/registry_check.py --config lab.conf --sudo --output "$out/registry.json"
python3 -B tests/live/registry_check.py --replay "$out/registry.json"
```

The client opens one downstream connection on B and writes 128 KiB chunks through HAProxy on A. It checks every acknowledged range and requires chunks served by A, B and A in order. The final PUT supplies the content digest. The client downloads the whole blob and hashes it before reporting success. Replay rechecks the recorded routes, timings and ownership receipts. The trace excludes blob contents and upload URLs.

If cMotion confirms a rollback, the client finishes the upload on the retained owner and checks the download. The driver records the rollback and exits nonzero even if the upload succeeded. Check `cmotion status` before starting another run. A successful round trip must start on A.

## Cold disk copy

The [disk pressure experiment](../../docs/linux-validation.md#disk-pressure) uses 2 GiB of random memory, a 1 GiB payload and a 4 GiB managed disk. Enable [local paging](#optional-local-paging) and restrict TCP 8082 and 18082 to the pair. Use a fresh deployment for each first-copy comparison. Reusing a volume can turn a disk test into a cache test.

In [Render and run](#render-and-run), replace the configuration generation inside the loop with the following. Keep the validation and installation steps. Omit `--baseline-disk-mibps 64` on the uncapped pair. This setting limits the initial disk payload only.

```sh
python3 -B tests/live/config.py "$node" "$A" "$B" 1024 512 \
    --bulk --auto-recover --stage-stopped --baseline-disk-mibps 64 > "$out/$node.json"
```

Start the lab proxy on A and bootstrap only `bulk` with `cmotion bootstrap bulk a`. Run `cmotion health bulk` and `cmotion check bulk b`. Then run on the workstation.

```sh
python3 -B tests/live/check.py "$out/bulk.json.gz" 2 25 --ssh-config lab.conf --sudo --workload bulk
python3 -B tests/live/audit.py "$out/bulk.json.gz"
```

Compare the largest gap over the full run with the gaps at each switch. Include the first copy even when both handoffs meet the budget.

## Optional local paging

For the accelerated comparison, use a fresh pair with the runtime installed and no workloads bootstrapped. Use the same kernel and Docker packages as for standard restore. In the recorded trials we also tested moving an existing project after an explicit `cmotion stop pocket SIGINT`, a runtime change on **both** idle guests and `cmotion cold-start pocket` on A. This maintenance step starts new processes. Start a new trace series after it.

On one builder, use the verified 4.3.1 archive above. Apply both [CRIU patches](../../nix/) in a fresh source directory before compiling. They are distributed under [CRIU's licence](../../nix/CRIU-COPYING).

```sh
patch --batch --fuzz=0 -p1 < /root/guest/nix/criu-lazy-parents.patch
patch --batch --fuzz=0 -p1 < /root/guest/nix/criu-freezer-poll.patch
make -j6 criu
strip criu/criu
sha256sum criu/criu
```

Copy the resulting executable to `/root/criu-paged` on each guest. Verify the hashes, then run once per guest as root. These wrappers select the patched CRIU for cMotion and the restore runtimes. Only slots with an active paging marker receive `--lazy-pages`.

```sh
set -eu
test -z "$(docker ps -q)"
install -D -m 755 /root/criu-paged /opt/cmotion/bin/criu
/opt/cmotion/bin/criu check --feature uffd
python3 -B /root/lab/linux_runtime.py /root/paged --slots 5 --paging
install -d -m 755 /usr/local/libexec
install -m 755 /usr/local/bin/cmotion /usr/local/libexec/cmotion
install -m 755 /root/paged/cmotion-runc* /usr/local/libexec/
install -m 755 /root/paged/cmotion /usr/local/bin/cmotion
dockerd --validate --config-file /root/paged/daemon.json
install -m 600 /root/paged/daemon.json /etc/docker/daemon.json
systemctl restart docker
```

Follow [Render and run](#render-and-run) with a new output directory. Keep `stageStopped` enabled for this comparison. Paging serves faults from the **destination's local checkpoint**. All checkpoint data travels before ownership changes. When finished, verify the ledger, retain only the evidence you need and destroy both disposable guests and their temporary keys, disks and firewall rules.
