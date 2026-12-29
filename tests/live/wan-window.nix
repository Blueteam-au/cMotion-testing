# Optional lab receiver only. Keep the pinned OpenSSH build and its
# authentication settings. Raise session flow control from 2 to 32 MiB.
{ pkgs, ... }: {
  services.openssh.package = pkgs.openssh.overrideAttrs (old: {
    postPatch = (old.postPatch or "") + ''
      substituteInPlace channels.h \
        --replace-fail '(64*CHAN_SES_PACKET_DEFAULT)' '(1024*CHAN_SES_PACKET_DEFAULT)'
    '';
  });
}
