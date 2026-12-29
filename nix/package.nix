{ lib, buildGoModule, makeWrapper, docker, openssh, util-linux, e2fsprogs, runc, criu
, systemd, coreutils, lvm2, thin-provisioning-tools, lazyRestore ? false, volumeTracking ? "full" }:
let
  checkpoint = if lazyRestore then import ./criu.nix { inherit criu; } else criu;
in
buildGoModule {
  pname = "cmotion";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [ ../go.mod ../main.go ../internal ../LICENSE ../NOTICE ];
  };
  vendorHash = null;
  nativeBuildInputs = [ makeWrapper ];
  postInstall = ''
    mv "$out/bin/cMotion" "$out/bin/cmotion"
    wrapProgram "$out/bin/cmotion" \
      --set C4_MIGRATE_LOCAL_PAGING ${if lazyRestore then "1" else "0"} \
      --set C4_MIGRATE_TRACKING ${volumeTracking} \
      --prefix PATH : ${lib.makeBinPath [ docker openssh util-linux e2fsprogs runc checkpoint systemd coreutils lvm2 thin-provisioning-tools ]}
    ln -s cmotion "$out/bin/cMotion"
    ln -s cmotion "$out/bin/c4-migrate"
    install -Dm444 -t "$out/share/doc/cmotion" LICENSE NOTICE
  '';
  meta = {
    mainProgram = "cmotion";
    license = lib.licenses.asl20;
  };
}
