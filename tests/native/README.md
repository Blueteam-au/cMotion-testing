# Native migration qualification

Use a disposable Docker host with permission to run privileged containers, kubectl, Bash, Python 3.11+, Go 1.25+ and a sibling application checkout. Allow several GiB of disk space. The lab creates an isolated K3s server and agent on a private Docker network. It binds the API to loopback on a random port. It builds the workload image into a temporary tar file and imports it directly into both containerd instances. The generated kubeconfig and join token are temporary. The script removes its own lab containers, volumes and network on exit. Docker image and builder caches can remain.

From cMotion-testing, choose new absolute output directories.

```sh
export CMOTION_SRC="$PWD/../C4-Migrate"
MOVES=4 tests/native/local.sh /tmp/native-memory
MOVES=4 LOCAL_PVC=1 tests/native/local.sh /tmp/native-storage
python3 -B tests/native/report.py /tmp/native-memory /tmp/native-storage > /tmp/native.csv
```

Review the [application guide](https://github.com/Blueteam-au/cMotion/blob/main/kubernetes/native/README.md) before running against actual workers. There is no cloud provisioning in these scripts. Do not run on a shared cluster. The operator's old host-workload Roles are insufficient for this experiment.

## What a trial checks

* Start with a new lab, a fresh journal, one gateway, a seeded ledger and a single witness Pod from client.yaml. The witness starts a new measured connection after Service warmup. It alternates reads and writes without retrying after measurement begins. It checks nonce, counter, digest, file descriptor and offset on every response. Keep that Pod alive across trials.
* trial.py uses the current journal owner and chooses the other worker. It checks the replacement UID, container ID, scheduled node and Ready condition, the terminal old Pod, unchanged gateway and witness, ongoing writes and independent checksum replay. For local PVCs it reads back the final checkpoint prefix and checks the live SQLite database. Write counts are cumulative. Never sum counts from successive samples of the same client.
* `--interrupt` kills the plugin while creating a standby, after the stopped dump, and after recording the commit. The detached guard must resolve each transaction. A refusal before an intended failure is recorded and the missing fault is attempted again, up to three extra attempts. Refusals are allowed only for bounded pre-copy decisions. A run with no commits fails.
* report.py joins archived journal receipts to client logs. Pass one directory per complete run, each containing journal/ and either final-client.jsonl, client.jsonl or results/client.jsonl. It requires a zero-based fresh client for each seed. It validates the chain of owner references and sequence of observed switches and writes CSV on stdout. An interrupted run with missing logs cannot prove continuity.
* audit.py takes two offline directory copies, owner first and retired second. It verifies each record and any SQLite schema data using Python's independent sqlite3 reader. It also checks that the retired ledger is a prefix of the owner. Never point it at active files.
* sample.py takes a duration in seconds. Run it on each Linux host while collecting a baseline and during migration. Difference busy_seconds over the elapsed interval to obtain average busy cores. MemAvailable includes unrelated system activity.

## Additional destructive failure tests

On a disposable Linux controller, with the same kubeconfig and journal and no other moves in flight, run the following. The first command kills one kubectl bridge child of its own controller during live copy. The second must run on worker-a with the owner on worker-b and crictl configured for the matching K3s runtime. It stops the newly created non-serving agent container after checking its identity. It leaves a failed Pod for inspection. Never manually stop the serving container.

```sh
python3 -B tests/native/disconnect.py --plugin "$plugin" --journal "$journal"
python3 -B tests/native/standby_failure.py --plugin "$plugin" --journal "$journal"
```

Use a new output directory for each trial. If execution stops, preserve the journal and inspect guard.log before retrying. The local Docker wrapper discards the cluster on exit, so use a dedicated pair for interactive recovery tests. For a DNS or image pull timeout, inspect CoreDNS and available Docker space. A failed SQLite check, changed process nonce, unknown owner or unexpected connection loss fails the run even when the plugin returned success.
