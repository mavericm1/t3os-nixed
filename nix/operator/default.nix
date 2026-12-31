{
  lib,
  writeShellApplication,
  python3,
  age,
  sops,
  openssh,
  git,
  gh,
  nixos-rebuild,
}:
writeShellApplication {
  name = "t3os-fleet";
  runtimeInputs = [
    age
    sops
    openssh
    git
    gh
    nixos-rebuild
  ];
  text = ''
    export T3OS_DISTRIBUTION=${import ../source.nix lib}
    exec ${python3}/bin/python3 -Es "$T3OS_DISTRIBUTION/nix/operator/fleet.py" "$@"
  '';
}
