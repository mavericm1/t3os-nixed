# Ordered GPT definitions shared by the installer's preview, repart and the first boot.
[
  {
    mount = "/boot";
    label = "t3os-efi";
    type = "esp";
    fs = "vfat";
    min = 1;
    max = 1;
  }
  {
    mount = "/";
    label = "t3os-root";
    type = "linux-generic";
    fs = "ext4";
    min = 32;
    max = 96;
  }
  {
    mount = "/var/lib/t3";
    label = "t3os-data";
    type = "linux-generic";
    fs = "xfs";
    min = 8;
    max = 64;
  }
  {
    mount = "/home";
    label = "t3os-home";
    type = "linux-generic";
    fs = "xfs";
    min = 12;
  }
]
