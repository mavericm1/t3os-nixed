# This generation works offline on every supported target. The next rebuild uses
# the actual hardware, UUIDs, hostname and public key from the machine record.
{ lib, ... }:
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
    "ata_piix"
  ];
  fileSystems = builtins.listToAttrs (
    map (
      p:
      lib.nameValuePair p.mount {
        device = "/dev/disk/by-partlabel/${p.label}";
        fsType = p.fs;
        options = lib.mkIf (p.fs == "vfat") [ "umask=0077" ];
      }
    ) (import ./layout.nix)
  );

  # The installer writes /etc/hostname and the public keys on the target.
  networking.hostName = "";
  services.openssh.authorizedKeysFiles = [ "/etc/t3os/first-boot/%u" ];
}
