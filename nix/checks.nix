{ nixpkgs, pkgs, module, cmotionSrc }:
let
  config = node: (nixpkgs.lib.nixosSystem {
    system = pkgs.stdenv.hostPlatform.system;
    modules = [
      module
      (import ../examples/pair.nix {
        inherit node;
        controllerAddress = "10.42.0.11";
        workerAddress = "10.42.0.12";
        # Type-check the public options without introducing real keys.
        controllerPublicKey = "ssh-ed25519 AAAAAAAAAAAAAAAA";
        workerHostKey = "ssh-ed25519 BBBBBBBBBBBBBBBB";
        workloads = import ../examples/lab-workload.nix;
        lazyRestore = true;
        composeSlots = 5;
        volumeTracking = "era";
        migration = {
          stageStopped = true;
          targetDeltaMs = 35;
          profile = "balanced";
          preferredPauseMs = 500;
          maxPauseMs = 999;
          drainMs = 50;
          overheadMs = 700;
          baselineDiskMiBps = 80;
          compressFinalMemory = true;
          forecastLeadMs = 75;
          autoRecover = true;
          paceDelayMs = 10;
          paceMaxDelayMs = 150;
          maxInFlight = 32;
          maxLatencyMs = 350;
          paceLeaseMs = 5000;
        };
      })
      { system.stateVersion = "26.11"; }
    ];
  }).config;
  a = config "a";
  b = config "b";
  cli = a.services.cmotion.package;
in
assert a.virtualisation.docker.daemon.settings.experimental;
assert b.virtualisation.docker.daemon.settings.runtimes.c4-restore.options ? BinaryName;
assert a.virtualisation.docker.daemon.settings.runtimes.c4-restore-0.options.CriuImagePath == "/run/c4-migrate/slot-0/fin";
assert b.virtualisation.docker.daemon.settings.runtimes.c4-restore-4.options.CriuWorkPath == "/run/c4-migrate/slot-4/work";
assert builtins.elem "dm-era" a.boot.kernelModules;
assert a.services.c4-migrate.configFile == a.services.cmotion.configFile;
assert cli.meta.mainProgram == "cmotion";
assert cli.meta.license.spdxId == "Apache-2.0";
assert builtins.any (k: pkgs.lib.hasPrefix ''restrict,from="10.42.0.11",command="${b.services.cmotion.package}/bin/cmotion worker" '' k) b.users.users.root.openssh.authorizedKeys.keys;
pkgs.runCommand "check-cmotion-pair" {} ''
  cmp ${cmotionSrc}/LICENSE ${cli}/share/doc/cmotion/LICENSE
  cmp ${cmotionSrc}/NOTICE ${cli}/share/doc/cmotion/NOTICE
  test ${cli}/bin/cmotion -ef ${cli}/bin/c4-migrate
  test ${cli}/bin/cmotion -ef ${cli}/bin/cMotion
  ${cli}/bin/cmotion --config ${a.services.cmotion.configFile} validate
  ${cli}/bin/cmotion --config ${b.services.cmotion.configFile} validate
  touch "$out"
''
