# Disposable test guests only. Restrict ingress with a private security group.
{ pkgs, ... }: {
  imports = [ ../../nix/module.nix ];
  services.c4-migrate = {
    enable = true;
    lazyRestore = true;
    volumeTracking = "era";
    stagingMiB = 4608;
    configFile = ./config.json;
  };
  networking.firewall.allowedTCPPorts = [ 8080 8081 8082 18080 18081 18082 ];
  environment.systemPackages = with pkgs; [ python3 haproxy jq ];
  system.stateVersion = "26.11";
}
