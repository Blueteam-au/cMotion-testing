{ lib, buildGoModule, makeWrapper, docker, openssh, util-linux, e2fsprogs, runc, criu }:
buildGoModule {
  pname = "c4-migrate";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.fileFilter (file: file.hasExt "go" || file.name == "go.mod") ../.;
  };
  vendorHash = null;
  nativeBuildInputs = [ makeWrapper ];
  postInstall = ''
    mv "$out/bin/C4-Migrate" "$out/bin/c4-migrate"
    wrapProgram "$out/bin/c4-migrate" \
      --prefix PATH : ${lib.makeBinPath [ docker openssh util-linux e2fsprogs runc criu ]}
  '';
  meta.mainProgram = "c4-migrate";
}
