{
  description = "C4-Migrate planned Docker handoff";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  outputs = { self, nixpkgs }: let
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};
  in {
    packages.${system} = {
      default = pkgs.callPackage ./nix/package.nix {};
      paging-criu = pkgs.callPackage ./nix/criu.nix {};
    };
    checks.${system} = {
      package = self.packages.${system}.default;
      pair = import ./nix/checks.nix {
        inherit pkgs nixpkgs;
        module = self.nixosModules.default;
      };
    };
    nixosModules.default = import ./nix/module.nix;
  };
}
