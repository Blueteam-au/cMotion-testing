{ cmotionSrc }:
{ lib, config, pkgs, ... }:
let
  cfg = config.services.cmotion;
  sourceRestriction = lib.optionalString (cfg.workerSourceAddress != null) ''from="${cfg.workerSourceAddress}",'';
  pagingCRIU = pkgs.callPackage ./criu.nix {};
  restoreRuntime = slot: pkgs.writeShellScript "c4-runc" ''
    export PATH=${pagingCRIU}/bin:$PATH
    args=()
    for arg in "$@"; do
      args+=("$arg")
      if [[ "$arg" == restore && -f ${slot}/work/paging ]]; then
        : >${slot}/work/runtime
        args+=(--lazy-pages)
      fi
    done
    exec ${pkgs.runc}/bin/runc "''${args[@]}"
  '';
  runtime = suffix: let slot = "/run/c4-migrate/slot${suffix}"; in {
    runtimeType = "io.containerd.runc.v2";
    options = {
      CriuImagePath = "${slot}/fin";
      Root = "/run/docker/runtime-runc";
      SystemdCgroup = true;
    } // lib.optionalAttrs cfg.lazyRestore {
      BinaryName = toString (restoreRuntime slot);
      CriuWorkPath = "${slot}/work";
    };
  };
  composeRuntimes = builtins.listToAttrs (lib.genList (i: {
    name = "c4-restore-${toString i}";
    value = runtime "-${toString i}";
  }) cfg.composeSlots);
  options = {
    enable = lib.mkEnableOption "cMotion CLI and restricted SSH worker";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix {
        inherit cmotionSrc;
        inherit (cfg) lazyRestore volumeTracking;
      };
    };
    volumeTracking = lib.mkOption {
      type = lib.types.enum [ "full" "verify" "era" ];
      default = "full";
      description = "Scan every block, audit dm-era against full scans, or read tracked changes after the verified baseline.";
    };
    lazyRestore = lib.mkEnableOption "local userfaultfd restore from verified staged pages using the pinned CRIU patch";
    composeSlots = lib.mkOption {
      type = lib.types.ints.between 0 8;
      default = 0;
      description = "Independent CRIU restore paths for the largest managed Compose project.";
    };
    configFile = lib.mkOption {
      type = lib.types.path;
      description = "Node configuration JSON. Keep secrets out of the Nix store.";
    };
    stagingMiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 3072;
      description = "RAM filesystem size for the single active migration on this node.";
    };
    workerPublicKey = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "ssh-ed25519 [A-Za-z0-9+/=]+( [^\n]*)?");
      default = null;
      description = "Dedicated controller public key for the forced-command SSH worker.";
    };
    workerSourceAddress = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "[0-9]+(\\.[0-9]+){3}");
      default = null;
      description = "Optional source IPv4 restriction for the forced-command key.";
    };
  };
in {
  imports = map (name:
    lib.mkAliasOptionModule [ "services" "c4-migrate" name ] [ "services" "cmotion" name ]
  ) (builtins.attrNames options);
  options.services.cmotion = options;
  config = lib.mkIf cfg.enable {
    assertions = [
      { assertion = pkgs.stdenv.hostPlatform.system == "x86_64-linux";
        message = "cMotion currently supports x86_64-linux."; }
    ];
    boot.kernelModules = [ "loop" ] ++ lib.optional (cfg.volumeTracking != "full") "dm-era";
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
        runtimes = { c4-restore = runtime ""; } // composeRuntimes;
      };
    };
    environment.systemPackages = [ cfg.package pkgs.criu pkgs.runc ];
    environment.etc."c4-migrate/config.json".source = cfg.configFile;
    systemd.tmpfiles.rules = [ "d /var/lib/c4-migrate 0700 root root -" ];
    users.users.root.openssh.authorizedKeys.keys = lib.optional (cfg.workerPublicKey != null)
      ''restrict,${sourceRestriction}command="${cfg.package}/bin/cmotion worker" ${cfg.workerPublicKey}'';
  };
}
