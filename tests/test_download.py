"""Round-trip a release from local files without network access."""

import hashlib
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
import download_iso


class Download(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(root))
        source = root / "release"
        source.mkdir()
        self.base = source.as_uri()
        self.image = Path(download_iso.ISO)
        self.checksums = source / "SHA256SUMS"
        self.parts = [source / f"{self.image}.part{i:03d}" for i in (1, 2)]
        self.parts[0].write_bytes(b"live-")
        self.parts[1].write_bytes(b"usb")
        self.contents = b"live-usb"
        data = [(self.image, self.contents)] + [(p, p.read_bytes()) for p in self.parts]
        self.checksums.write_text(
            "".join(
                f"{hashlib.sha256(block).hexdigest()}  {path.name}\n"
                for path, block in data
            )
        )

    def test_join_and_refuse_overwrite(self):
        download_iso.download(self.base)
        self.assertEqual(self.image.read_bytes(), self.contents)
        with self.assertRaises(FileExistsError):
            download_iso.download(self.base)

    def test_reject_damaged_part(self):
        self.parts[1].write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "part002"):
            download_iso.download(self.base)
        self.assertFalse(self.image.exists())

    def test_reject_incomplete_manifest(self):
        lines = self.checksums.read_text().splitlines()
        self.checksums.write_text("\n".join(lines[:2]))
        with self.assertRaisesRegex(ValueError, "mismatch"):
            download_iso.download(self.base)
        self.assertFalse(self.image.exists())

    def test_only_expected_ordered_part_filenames(self):
        data = self.checksums.read_text()
        for invalid in ("part001", "part003", "part002/other"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                download_iso.manifest(data.replace("part002", invalid))
