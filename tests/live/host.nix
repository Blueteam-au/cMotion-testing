# Disposable test guests only. Restrict ingress with a private security group.
{ pkgs, ... }: {
  imports = [ ../../nix/module.nix ];
  services.c4-migrate = {
    enable = true;
    stagingMiB = 3072;
    configFile = ./config.json;
  };
  networking.firewall.allowedTCPPorts = [ 8080 18080 ];
  environment.systemPackages = with pkgs; [ python3 haproxy jq ];
  system.stateVersion = "26.11";
}
