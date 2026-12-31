# Local, offline flake input for new fleets and installations. Keep the user's
# private inventory, working tree and build outputs out of the distribution.
lib:
lib.fileset.toSource {
  root = ../.;
  fileset = lib.fileset.unions [
    ../flake.nix
    ../flake.lock
    ../nix
    ../installer
    ../templates
    ../tests
  ];
}
