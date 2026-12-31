{
  description = "My T3OS Nixed fleet";

  # The offline installer includes a local copy. For a shared Git repo, change
  # this to the published flake URL and lock the input before opening PRs.
  inputs.t3os.url = "path:./t3os-nixed";

  outputs =
    { t3os, ... }:
    let
      entries = builtins.readDir ./hosts;
      names = builtins.filter (n: entries.${n} == "directory") (builtins.attrNames entries);
    in
    {
      nixosConfigurations = t3os.lib.mkFleet {
        common = [ ./common.nix ];
        hosts = builtins.listToAttrs (
          map (
            name:
            let
              dir = ./hosts + "/${name}";
              enrolled = builtins.pathExists (dir + "/enrollment.json");
            in
            {
              inherit name;
              value.imports =
                (if enrolled then [ (t3os.lib.enrolledHost name dir) ] else [ ])
                ++ (if !enrolled || builtins.pathExists (dir + "/default.nix") then [ dir ] else [ ])
                ++ [
                  (import ./settings.nix name)
                  (import ./preferences.nix name)
                ];
            }
          ) names
        );
      };
      packages = builtins.mapAttrs (_: p: { inherit (p) fleet; }) t3os.packages;
    };
}
