# 'make guest' installs this as flake.nix in the disposable system tree.
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  outputs = { nixpkgs, ... }: {
    packages.x86_64-linux.paging-criu = nixpkgs.legacyPackages.x86_64-linux.callPackage ./nix/criu.nix {};
    nixosConfigurations.test = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [ ./configuration.nix ./tests/live/host.nix ./key.nix ];
    };
  };
}
