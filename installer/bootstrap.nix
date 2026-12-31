# The first generation uses GPT labels. The installer captures the actual
# devices, including LUKS UUIDs, in the machine's hardware configuration.
{ lib, encrypted, ... }:
let
  layout = import ./layout.nix;
  protect = p: encrypted && p.mount != "/boot";
  partition = p: "/dev/disk/by-partlabel/${p.label}";
in
{
  imports = [
    ../nix/modules/appliance.nix
    ./machine.nix
  ];
  nixpkgs.hostPlatform = "x86_64-linux";
  boot.initrd.availableKernelModules = [
    "xhci_pci"
    "ehci_pci"
    "ahci"
    "vmd"
    "nvme"
    "usbhid"
    "usb_storage"
    "sd_mod"
    "virtio_pci"
    "virtio_blk"
    "virtio_scsi"
    "sym53c8xx"
    "megaraid_sas"
    "vmw_pvscsi"
    "ata_piix"
  ];
  boot.initrd.luks.devices = builtins.listToAttrs (
    map (p: lib.nameValuePair p.label { device = partition p; }) (builtins.filter protect layout)
  );
  fileSystems = builtins.listToAttrs (
    map (
      p:
      lib.nameValuePair p.mount {
        device = if protect p then "/dev/mapper/${p.label}" else partition p;
        fsType = p.fs;
        options = lib.mkIf (p.fs == "vfat") [ "umask=0077" ];
      }
    ) layout
  );

  # The installer creates the login and writes /etc/hostname and the public keys.
  t3os.adminUser = null;
  users.mutableUsers = true;
  networking.hostName = "";
  services.openssh.authorizedKeysFiles = [ "/etc/t3os/first-boot/%u" ];
}
