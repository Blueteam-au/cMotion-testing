{
  description = "C4-Migrate planned Docker handoff";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  outputs = { self, nixpkgs }: let
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};
  in {
    packages.${system}.default = pkgs.callPackage ./nix/package.nix {};
    checks.${system}.package = self.packages.${system}.default;
    nixosModules.default = import ./nix/module.nix;
  };
}
