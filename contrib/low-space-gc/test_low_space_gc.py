import unittest
from unittest.mock import patch

import low_space_gc as gc


class SpaceTest(unittest.TestCase):
    @patch("low_space_gc.subprocess.run")
    @patch("low_space_gc.time.monotonic", return_value=100)
    @patch("low_space_gc.shutil.disk_usage")
    def test_threshold_and_retry(self, usage, clock, run):
        usage.return_value.free = 8 * gc.GIB
        self.assertEqual(gc.check(0), 0)
        usage.assert_called_once_with("/nix/store")
        run.assert_not_called()

        usage.return_value.free -= 1
        retry = gc.check(0)
        run.assert_called_once_with(
            ["/run/current-system/sw/bin/nix", "store", "gc", "--max", "4294967297"],
            check=True,
        )
        clock.return_value = 399
        self.assertEqual(gc.check(retry), 400)
        self.assertEqual(run.call_count, 1)
        clock.return_value = 400
        gc.check(retry)
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
