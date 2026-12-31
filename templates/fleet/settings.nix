# Agent-authored changes are data. Only operators maintain the Nix that
# interprets it. Adding a field here is a fleet-wide policy decision.
name:
{ lib, ... }:
let
  allAttrs = pred: values: builtins.isAttrs values && lib.all lib.id (lib.mapAttrsToList pred values);
  read =
    path:
    let
      data = builtins.fromJSON (builtins.readFile path);
      keys = [
        "services"
        "sysctl"
        "tcpPorts"
        "udpPorts"
      ];
      valid =
        builtins.isAttrs data
        && lib.all (key: builtins.elem key keys) (builtins.attrNames data)
        && allAttrs (
          key: value: builtins.match "[A-Za-z][A-Za-z0-9_-]*" key != null && builtins.isBool value
        ) (data.services or { })
        && allAttrs (
          key: value: builtins.match "[A-Za-z0-9_][A-Za-z0-9_.-]*" key != null && builtins.isInt value
        ) (data.sysctl or { })
        && lib.all lib.types.port.check (data.tcpPorts or [ ])
        && lib.all lib.types.port.check (data.udpPorts or [ ]);
    in
    if valid then data else throw "Unsupported fleet settings in ${toString path}";
  local = ./settings/hosts + "/${name}.json";
  settings = lib.recursiveUpdate (read ./settings/fleet.json) (
    if builtins.pathExists local then read local else { }
  );
in
{
  services = lib.mapAttrs (_: enable: { inherit enable; }) (settings.services or { });
  boot.kernel.sysctl = settings.sysctl or { };
  networking.firewall = {
    allowedTCPPorts = settings.tcpPorts or [ ];
    allowedUDPPorts = settings.udpPorts or [ ];
  };
}
