# Used only by the opt-in local lazy restore path. Keep the distro default
# untouched for other Docker workloads and normal CRIU invocations.
{ criu }:
assert criu.version == "4.3.1";
criu.overrideAttrs (previous: {
  pname = "c4-criu";
  patches = (previous.patches or []) ++ [
    ./criu-lazy-parents.patch
    ./criu-freezer-poll.patch
  ];
})
