#!/usr/bin/env bash
# Each GitHub release asset must be smaller than 2 GiB.
set -euo pipefail
source_iso=$(realpath -e "$1")
image=$(basename "$source_iso")
[[ "$image" == t3os-nixed-x86_64-linux.iso && -s "$source_iso" ]]
mkdir -- "$2"
cp installer/download_iso.py "$2/download-iso.py"
cd "$2"
split --bytes=1900MiB --numeric-suffixes=1 --suffix-length=3 "$source_iso" "$image.part"
(cd "$(dirname "$source_iso")" && sha256sum "$image") > SHA256SUMS
sha256sum "$image".part??? >> SHA256SUMS
# Validate the exact manifest and download path using the same public helper.
python3 - <<'PY'
from pathlib import Path
from runpy import run_path
helper = run_path("download-iso.py")
helper["download"](Path.cwd().as_uri())
Path(helper["ISO"]).unlink()
PY
cat SHA256SUMS
