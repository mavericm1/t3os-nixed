# Agent-authored changes are data. Only operators maintain the Nix that
# interprets it. Adding a field here is a fleet-wide policy decision.
name:
{ lib, ... }:
let
  inherit (builtins) isBool isInt isString;
  allAttrs = pred: values: builtins.isAttrs values && lib.all lib.id (lib.mapAttrsToList pred values);
  fields = schema: allAttrs (key: value: builtins.hasAttr key schema && schema.${key} value);
  list = pred: values: builtins.isList values && lib.all pred values;
  matches = pattern: value: isString value && builtins.match pattern value != null;
  interface =
    s:
    matches "[A-Za-z0-9_.-]{1,15}" s
    && !(builtins.elem s [
      "."
      ".."
    ]);
  ports = {
    tcpPorts = list lib.types.port.check;
    udpPorts = list lib.types.port.check;
  };
  # Validate each file before merging. Never pass an arbitrary module or
  # unvalidated attribute name to the NixOS module system.
  schema = ports // {
    services = fields (
      lib.genAttrs [
        "avahi"
        "fstrim"
        "fwupd"
        "power-profiles-daemon"
        "printing"
        "qemuGuest"
        "tailscale"
        "thermald"
      ] (_: isBool)
    );
    sysctl = allAttrs (
      key: value: matches "[A-Za-z0-9_][A-Za-z0-9_.-]*" key && key != "_type" && isInt value
    );
    graphics = fields {
      intelMedia = isBool;
      xeDeviceIds = list (matches "[0-9a-f]{4}");
    };
    hardware = fields {
      bluetooth = isBool;
      bluetoothPowerOnBoot = isBool;
    };
    networking = fields {
      wifiPowersave = isBool;
      interfaces = allAttrs (key: value: interface key && key != "_type" && fields ports value);
    };
    streaming = fields {
      enable = isBool;
      autoStart = isBool;
      hardwareEncoding = isBool;
      resolution = matches "[1-9][0-9]{2,3}x[1-9][0-9]{2,3}";
      interfaces = list interface;
    };
  };
  read =
    path:
    let
      data = builtins.fromJSON (builtins.readFile path);
    in
    if fields schema data then data else throw "Unsupported fleet settings in ${toString path}";
  local = ./settings/hosts + "/${name}.json";
  settings = lib.recursiveUpdate (read ./settings/fleet.json) (
    if builtins.pathExists local then read local else { }
  );
  # An explicit operator override (including preferences.json) wins. These
  # values take precedence over the installer's mkDefault hardware choices.
  requested = lib.mkOverride 900;
  optional = attrs: key: lib.mkIf (builtins.hasAttr key attrs) (requested attrs.${key});
  hw = settings.hardware or { };
  net = settings.networking or { };
  openPorts = p: {
    allowedTCPPorts = p.tcpPorts or [ ];
    allowedUDPPorts = p.udpPorts or [ ];
  };
in
{
  services = lib.mapAttrs (_: enabled: { enable = requested enabled; }) (settings.services or { });
  boot.kernel.sysctl = settings.sysctl or { };
  networking.firewall = openPorts settings // {
    interfaces = lib.mapAttrs (_: openPorts) (net.interfaces or { });
  };
  networking.networkmanager.wifi.powersave = optional net "wifiPowersave";
  hardware.bluetooth = {
    enable = optional hw "bluetooth";
    powerOnBoot = optional hw "bluetoothPowerOnBoot";
  };
  t3os.graphics = lib.mapAttrs (_: requested) (settings.graphics or { });
  t3os.streaming = lib.mapAttrs (_: requested) (settings.streaming or { });
}
