# Disposable test guests only. Restrict ingress with a private security group.
{ pkgs, ... }: {
  imports = [ (import ../../nix/module.nix { cmotionSrc = ../../cmotion; }) ];
  services.cmotion = {
    enable = true;
    lazyRestore = true;
    volumeTracking = "era";
    stagingMiB = 4608;
    composeSlots = 5;
    configFile = ./config.json;
  };
  networking.firewall.allowedTCPPorts = [ 8080 8081 8082 8083 8084 8085 18080 18081 18082 18083 18084 18085 ];
  environment.systemPackages = with pkgs; [ python3 haproxy jq ];
  system.stateVersion = "26.11";
}
