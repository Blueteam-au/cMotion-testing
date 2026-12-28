# Copy as flake.nix next to a disposable guest's existing configuration.nix.
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  outputs = { nixpkgs, ... }: {
    nixosConfigurations.test = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [ ./configuration.nix ./tests/live/host.nix ./key.nix ];
    };
  };
}
