"""Monitor the Nix store filesystem without pruning profile generations."""

import shutil
import subprocess
import time

GIB = 1024**3
MIN_FREE = 8 * GIB
TARGET_FREE = 12 * GIB
CHECK_SECONDS = 5
RETRY_SECONDS = 300


def check(next_attempt):
    free = shutil.disk_usage("/nix/store").free
    if free >= MIN_FREE or time.monotonic() < next_attempt:
        return next_attempt

    amount = TARGET_FREE - free
    print(f"{free} bytes free, requesting {amount} bytes from Nix GC", flush=True)
    subprocess.run(
        ["/run/current-system/sw/bin/nix", "store", "gc", "--max", str(amount)],
        check=True,
    )
    # Avoid repeated store scans when live paths prevent recovery.
    return time.monotonic() + RETRY_SECONDS


def main():
    next_attempt = 0
    while True:
        next_attempt = check(next_attempt)
        time.sleep(CHECK_SECONDS)


if __name__ == "__main__":
    main()
