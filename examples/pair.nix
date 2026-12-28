# Import alongside c4-migrate.nixosModules.default on both machines.
# Only public values enter this module. Install the private key separately.
{ node, controllerAddress, workerAddress, controllerPublicKey, workerHostKey
, workloads, hook ? "/etc/c4-migrate/handoff", migration ? {}
, lazyRestore ? false, volumeTracking ? "full", stagingMiB ? 4608, composeSlots ? 0 }:
{ lib, pkgs, ... }:
let
  controller = node == "a";
  cfg = {
    inherit node workloads hook migration;
    controller = "a";
    nodes = {
      a.address = controllerAddress;
      b = { address = workerAddress; ssh = "c4-b"; };
    };
  };
in {
  services.c4-migrate = {
    enable = true;
    inherit lazyRestore volumeTracking stagingMiB composeSlots;
    configFile = pkgs.writeText "c4-migrate-${node}.json" (builtins.toJSON cfg);
    workerPublicKey = if controller then null else controllerPublicKey;
    workerSourceAddress = if controller then null else controllerAddress;
  };
  programs.ssh = lib.mkIf controller {
    knownHosts.c4-b = { hostNames = [ "c4-b" ]; publicKey = workerHostKey; };
    extraConfig = ''
      Host c4-b
        HostName ${workerAddress}
        HostKeyAlias c4-b
        User root
        IdentityFile /var/lib/c4-migrate/ssh/worker
        IdentitiesOnly yes
        StrictHostKeyChecking yes
        ForwardAgent no
    '';
  };
}
