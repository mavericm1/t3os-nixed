# Settings written by administrators through t3os-manage. This file and the
# per-host preferences live outside the paths agents can change.
name:
{ lib, ... }:
let
  file = ./hosts + "/${name}/preferences.json";
  prefs = if builtins.pathExists file then builtins.fromJSON (builtins.readFile file) else { };
  known = [
    "tailscale"
    "t3Code"
    "streaming"
    "autoStart"
    "hardwareEncoding"
    "resolution"
    "interfaces"
    "deployment"
    "approvers"
  ];
in
{
  assertions = [
    {
      assertion = lib.all (key: builtins.elem key known) (builtins.attrNames prefs);
      message = "Unknown preference for ${name}.";
    }
  ];
  services.tailscale.enable = lib.mkIf (prefs ? tailscale) prefs.tailscale;
  t3os.server.enable = lib.mkIf (prefs ? t3Code) prefs.t3Code;
  t3os.deployment = {
    mode = lib.mkIf (prefs ? deployment) prefs.deployment;
    approvers = lib.mkIf (prefs ? approvers) prefs.approvers;
  };
  t3os.streaming = {
    enable = lib.mkIf (prefs ? streaming) prefs.streaming;
    autoStart = lib.mkIf (prefs ? autoStart) prefs.autoStart;
    hardwareEncoding = lib.mkIf (prefs ? hardwareEncoding) prefs.hardwareEncoding;
    resolution = lib.mkIf (prefs ? resolution) prefs.resolution;
    interfaces = lib.mkIf (prefs ? interfaces) prefs.interfaces;
  };
}
