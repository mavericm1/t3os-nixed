"""Write and verify a T3OS installer stream on a confirmed Linux USB stick."""

import fcntl
import hashlib
import os
import re
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

SECTOR = 2048
HEADER_SIZE = 18 * SECTOR
VOLUME_SET = slice(16 * SECTOR + 190, 16 * SECTOR + 318)
BLKFLSBUF = 0x1261  # Linux <linux/fs.h>
BLKGETDISKSEQ = 0x80081280


def helper(disk):
    # Only this isolated helper needs device access. ISO preparation, prompts
    # and opening the input file all run under the operator's own account.
    return [
        "sudo",
        "--",
        sys.executable,
        "-I",
        Path(__file__).resolve(),
        disk["path"],
        disk["maj:min"],
        str(disk["disk-seq"]),
        str(disk["size"]),
    ]


def read_installer(disk):
    # The helper prefixes the profile with the fixed-width ISO 9660 volume
    # set ID. Older media have no release label. Do not display untrusted IDs.
    data = subprocess.check_output([*helper(disk), "read"], stdin=subprocess.DEVNULL)
    width = VOLUME_SET.stop - VOLUME_SET.start
    return data[width:], data[:width].rstrip(b" ")


def write(disk, image, raw, *, update=False):
    action = "update" if update else "write"
    digest = hashlib.sha256(raw).hexdigest()
    # sudo may relay a regular file through a pipe. Preserve its padding too.
    info = os.fstat(image.fileno())
    length = str(info.st_size) if stat.S_ISREG(info.st_mode) else "stream"
    subprocess.run([*helper(disk), action, digest, length], stdin=image, check=True)


def check_device(fd, number, sequence):
    # A drive can be unplugged while sudo is prompting. Match the open file
    # descriptor itself to the lsblk snapshot, including the kernel disk ID.
    info = os.fstat(fd)
    if (
        not stat.S_ISBLK(info.st_mode)
        or f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" != number
        or int.from_bytes(fcntl.ioctl(fd, BLKGETDISKSEQ, bytes(8)), sys.byteorder)
        != sequence
    ):
        raise ValueError("USB device changed since confirmation.")
    device = Path("/sys/dev/block", number).resolve(strict=True)
    if (
        not any(re.fullmatch(r"usb\d+", part) for part in device.parts)
        or (device / "removable").read_text().strip() != "1"
        or (device / "partition").exists()
    ):
        raise ValueError("Expected a whole removable USB stick.")


def image_size(header, file_size=None):
    # T3OS uses a hybrid MBR, an ISO 9660 primary volume descriptor at
    # sector 16 and an El Torito boot record at sector 17.
    volume = header[16 * SECTOR : 17 * SECTOR]
    if (
        len(header) != HEADER_SIZE
        or header[510:512] != b"\x55\xaa"
        or not volume.startswith(b"\x01CD001\x01")
        or volume[40:72].rstrip(b" ") != b"T3OS_NIXED"
        or not header.startswith(b"\x00CD001\x01EL TORITO SPECIFICATION", 17 * SECTOR)
    ):
        raise ValueError("Choose a complete bootable T3OS Nixed image.")
    size = int.from_bytes(volume[80:84], "little") * SECTOR
    if size <= HEADER_SIZE or (file_size is not None and file_size < size):
        raise ValueError("Incomplete T3OS Nixed image.")
    # xorriso streams with -padding 0. Preserve any padding on an existing ISO.
    return size if file_size is None else file_size


def check_image(path, capacity):
    if not path.is_file():
        raise ValueError("Choose a regular T3OS Nixed ISO file.")
    with path.open("rb") as image:
        size = image_size(image.read(HEADER_SIZE), os.fstat(image.fileno()).st_size)
    if size > capacity:
        raise ValueError("Image is too large for this USB stick.")


def device_profile(device, *, include_volume_set=False):
    """Read only the fixed T3OS root file from an unmounted ISO 9660 disk."""
    device.seek(0)
    header = device.read(HEADER_SIZE)
    size = image_size(header)
    if size > device.seek(0, os.SEEK_END):
        raise ValueError("Incomplete USB installer.")

    def extent(record):
        # Both the root directory and profile occupy one contiguous extent.
        # Never follow paths, links or continuation records from the device.
        start = int.from_bytes(record[2:6], "little") * SECTOR
        length = int.from_bytes(record[10:14], "little")
        if (
            record[1]
            or record[26]
            or record[27]
            or not 0 < length <= 64 * 1024
            or start < HEADER_SIZE
            or start + length > size
        ):
            raise ValueError("Invalid USB installer file extent.")
        device.seek(start)
        data = device.read(length)
        if len(data) != length:
            raise ValueError("Incomplete USB installer file.")
        return data

    # The primary volume descriptor contains the root record at byte 156.
    root = extent(header[16 * SECTOR + 156 : 16 * SECTOR + 190])
    profile = None
    for offset in range(0, len(root), SECTOR):
        block = root[offset : offset + SECTOR]
        while block and block[0]:
            entry, block = block[: block[0]], block[block[0] :]
            if len(entry) < 34 or len(entry) != entry[0]:
                raise ValueError("Invalid USB installer directory.")
            # ISO levels 1 and 3 use different aliases for the same Rock Ridge name.
            if entry[33 : 33 + entry[32]] in (b"T3OS_PRO.;1", b"T3OS_PROFILE.;1"):
                if (
                    profile is not None
                    or entry[25]
                    or b"NM\x11\x01\x00t3os-profile" not in entry
                ):
                    raise ValueError("Unexpected USB profile record.")
                profile = extent(entry)
    if profile is None:
        raise ValueError("No T3OS install profile on this USB stick.")
    if include_volume_set:
        return header[VOLUME_SET] + profile
    return profile


def transfer(source, size, *, target=None, header=b""):
    digest = hashlib.sha256()
    action = "Writing" if target else "Verifying"
    done = 0
    percent = -1
    while done < size:
        data = header or source.read(min(4 * 1024**2, size - done))
        header = b""
        if not data:
            raise ValueError(f"{action} stopped early after {done} bytes.")
        if target and target.write(data) != len(data):
            raise OSError("Short write to USB stick.")
        digest.update(data)
        done += len(data)
        if done * 100 // size != percent:
            percent = done * 100 // size
            print(f"\r{action} USB  {percent:3d}%", end="", flush=True)
    print(flush=True)
    return digest.hexdigest()


def write_verified(
    source, target, capacity, *, file_size=None, profile_hash=None, update=False
):
    if update and hashlib.sha256(device_profile(target)).hexdigest() != profile_hash:
        raise ValueError(
            "USB profile changed since it was backed up. USB stick untouched."
        )
    header = source.read(HEADER_SIZE)
    size = image_size(header, file_size)
    if size > capacity:
        raise ValueError("Image is too large for this USB stick.")
    target.seek(0)
    expected = transfer(source, size, target=target, header=header)
    if source.read(1):
        raise ValueError("Image is longer than expected.")
    target.flush()
    os.fsync(target.fileno())
    # Read back from the device rather than verifying Linux's write cache.
    fcntl.ioctl(target.fileno(), BLKFLSBUF)
    target.seek(0)
    if transfer(target, size) != expected:
        raise ValueError("USB verification failed. Do not boot this stick.")
    if (
        profile_hash
        and hashlib.sha256(device_profile(target)).hexdigest() != profile_hash
    ):
        raise ValueError("USB profile verification failed.")
    return expected


@contextmanager
def open_device(path, number, sequence, capacity, *, read_only):
    if not re.fullmatch(r"/dev/sd[a-z]+", path):
        raise ValueError("Expected a whole USB disk path.")
    # Linux refuses O_EXCL if the disk or a partition has become busy.
    flags = os.O_RDONLY if read_only else os.O_RDWR
    fd = os.open(path, flags | os.O_EXCL | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb" if read_only else "r+b") as target:
        check_device(fd, number, sequence)
        if target.seek(0, os.SEEK_END) != capacity:
            raise ValueError("USB capacity changed since confirmation.")
        yield target


def main():
    path, number, sequence, capacity, action, *args = sys.argv[1:]
    if os.geteuid() != 0 or sys.stdin.isatty():
        raise ValueError("Use t3os-manage to select and confirm the USB stick.")
    reading = action == "read"
    if reading:
        if args or sys.stdout.isatty():
            raise ValueError("Use t3os-manage to read the existing profile.")
    elif (
        action not in ("write", "update")
        or len(args) != 2
        or not re.fullmatch(r"[0-9a-f]{64}", args[0])
        or not re.fullmatch(r"stream|[1-9][0-9]{0,19}", args[1])
    ):
        raise ValueError("Invalid USB operation, profile checksum or image size.")
    with open_device(
        path, number, int(sequence), int(capacity), read_only=reading
    ) as target:
        if reading:
            sys.stdout.buffer.write(device_profile(target, include_volume_set=True))
            return
        source = sys.stdin.buffer
        length = None if args[1] == "stream" else int(args[1])
        digest = write_verified(
            source,
            target,
            int(capacity),
            file_size=length,
            profile_hash=args[0],
            update=action == "update",
        )
    print(f"Verified SHA-256 {digest}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyboardInterrupt) as error:
        sys.exit(f"USB operation stopped. {error}")
