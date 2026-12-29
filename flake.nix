{
  description = "cMotion packaging and migration tests";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  inputs.cmotion = {
    url = "git+https://github.com/Blueteam-au/cMotion.git?ref=main";
    flake = false;
  };
  outputs = { self, nixpkgs, cmotion }: let
    cmotionSrc = cmotion.outPath;
    system = "x86_64-linux";
    pkgs = nixpkgs.legacyPackages.${system};
  in {
    packages.${system} = {
      default = pkgs.callPackage ./nix/package.nix { inherit cmotionSrc; };
      paging-criu = pkgs.callPackage ./nix/criu.nix {};
    };
    checks.${system} = {
      package = self.packages.${system}.default.overrideAttrs (previous: {
        doCheck = true;
        preCheck = (previous.preCheck or "") + ''
          cp ${./tests/go}/*_test.go internal/migration/
        '';
      });
      pair = import ./nix/checks.nix {
        inherit pkgs nixpkgs cmotionSrc;
        module = self.nixosModules.default;
      };
    };
    nixosModules.default = import ./nix/module.nix { inherit cmotionSrc; };
  };
}
