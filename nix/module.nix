{ lib, config, pkgs, ... }:
let
  cfg = config.services.c4-migrate;
in {
  options.services.c4-migrate = {
    enable = lib.mkEnableOption "C4-Migrate CLI and restricted SSH worker";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix {};
    };
    configFile = lib.mkOption {
      type = lib.types.path;
      description = "Node configuration JSON. Keep secrets out of the Nix store.";
    };
    stagingMiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 2048;
      description = "RAM filesystem size for the single active migration on this node.";
    };
    workerPublicKey = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "ssh-ed25519 [A-Za-z0-9+/=]+( [^\n]*)?");
      default = null;
      description = "Dedicated controller public key for the forced-command SSH worker.";
    };
  };
  config = lib.mkIf cfg.enable {
    assertions = [
      { assertion = pkgs.stdenv.hostPlatform.system == "x86_64-linux";
        message = "C4-Migrate currently supports x86_64-linux."; }
    ];
    boot.kernelModules = [ "loop" ];
    fileSystems."/run/c4-migrate" = {
      device = "tmpfs";
      fsType = "tmpfs";
      options = [ "size=${toString cfg.stagingMiB}M" "mode=0700" "noswap" "nosuid" "nodev" "noexec" ];
    };
    virtualisation.docker = {
      enable = true;
      extraPackages = [ pkgs.criu ];
      daemon.settings = {
        experimental = true;
        runtimes.c4-restore = {
          runtimeType = "io.containerd.runc.v2";
          options = {
            CriuImagePath = "/run/c4-migrate/slot/fin";
            Root = "/run/docker/runtime-runc";
            SystemdCgroup = true;
          };
        };
      };
    };
    environment.systemPackages = [ cfg.package pkgs.criu pkgs.runc ];
    environment.etc."c4-migrate/config.json".source = cfg.configFile;
    systemd.tmpfiles.rules = [ "d /var/lib/c4-migrate 0700 root root -" ];
    users.users.root.openssh.authorizedKeys.keys = lib.optional (cfg.workerPublicKey != null)
      ''restrict,command="${cfg.package}/bin/c4-migrate worker" ${cfg.workerPublicKey}'';
  };
}
