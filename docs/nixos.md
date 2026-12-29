# Deploy cMotion on NixOS

The flake provides `packages.x86_64-linux.default`, `packages.x86_64-linux.paging-criu` and `nixosModules.default`. Use this module for deployment. The [disposable lab](../tests/live/README.md) adds test workloads and opens guest ports.

## Configure the flake

Add [cMotion-testing](https://github.com/Blueteam-au/cMotion-testing) to your host flake. The machine evaluating the flake needs Git access to this repository and the private [cMotion source](https://github.com/Blueteam-au/cMotion).

```nix
inputs.cmotion.url = "git+https://github.com/Blueteam-au/cMotion-testing.git?ref=main";
inputs.nixpkgs.follows = "cmotion/nixpkgs";
```

This example uses the same nixpkgs revision as cMotion. Run `nix flake lock` in the host flake directory. Review the pinned revisions and use the same lock file on both hosts.

## Configure the pair

Read the [operator guide](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md) before enabling the module.

1. Define each host’s hardware configuration, SSH service and network policy in the host flake.
2. On the controller generate a dedicated Ed25519 key at `/var/lib/c4-migrate/ssh/worker`. Restrict the directory to 0700 and private file to 0600. Obtain B's verified Ed25519 host public key through the provisioning system. The example's `controllerPublicKey` is A's dedicated **public** key and `workerHostKey` is B's SSH host **public** key. Never put the private key in the flake.
3. Import the module and the example below for each node. Substitute the correct addresses and key files. The example workload is synthetic and intended for qualification. Provide a real handoff executable on A at the configured absolute path.

```nix
# In the host's nixosSystem modules list, with cmotion bound to the flake input
[
  cmotion.nixosModules.default
  (import (cmotion + "/examples/pair.nix") {
    node = "a"; # use "b" on the second node
    controllerAddress = "10.42.0.11";
    workerAddress = "10.42.0.12";
    controllerPublicKey = builtins.head (builtins.split "\n" (builtins.readFile ./controller.pub));
    workerHostKey = builtins.head (builtins.split "\n" (builtins.readFile ./worker-host.pub));
    hook = "/etc/c4-migrate/handoff";
    workloads = import (cmotion + "/examples/lab-workload.nix");
    stagingMiB = 4608;
    lazyRestore = false;
    volumeTracking = "full";
  })
]
```

4. Switch both systems with `nixos-rebuild switch` using the host flake. Docker runtime configuration changes may restart the daemon. Drain any existing workloads before changing it. Confirm `docker info` shows the runtime and `criu check` plus `criu check --feature mem_dirty_track` succeed. Enable key-only SSH for B via the host's configuration. The example uses `HostKeyAlias c4-b`, a dedicated identity, a forced command and a source-address restriction. Check the address B actually sees when using a tunnel or NAT.
5. Pre-pull the configured application and network holder images on **both** machines. The holder runs only `sleep infinity` with all capabilities dropped. It is pinned in [`config.go`](https://github.com/Blueteam-au/cMotion/blob/main/internal/migration/config.go).

```sh
docker pull python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
cmotion validate
```

Once both hosts pass validation, [start the demo](https://github.com/Blueteam-au/cMotion/blob/main/docs/operations.md#start-the-demo) on the controller.

## Compose projects

Render the project on a trusted workstation using the [Compose guide](https://github.com/Blueteam-au/cMotion/blob/main/docs/compose.md#render-once).

With the [pair module](../examples/pair.nix), add these arguments on both hosts. Choose timings from your own measured load. Provision at least one restore slot per service in the largest project. The controller serializes different projects.

```nix
workloads = builtins.fromJSON (builtins.readFile ./workloads.json);
composeSlots = 2;
lazyRestore = true;
volumeTracking = "era";
stagingMiB = 4608;
migration = {
  stageStopped = true;
  profile = "availability";
  preferredPauseMs = 500;
  maxPauseMs = 999;
  drainMs = 50;
  overheadMs = 500;
  maxSeconds = 1200;
  diskVerification = "readback";
};
```

## Optional tuning

The [pair example](../examples/pair.nix) accepts these lab settings after qualification.

```nix
lazyRestore = true;
volumeTracking = "era";
stagingMiB = 4608;
migration = {
  stageStopped = true;
  targetDeltaMs = 35;
  profile = "balanced";
  preferredPauseMs = 500;
  maxPauseMs = 999;
  drainMs = 50;
  overheadMs = 400;
};
```
