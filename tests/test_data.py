from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from teledet.data import matches_data, suite_dir, validate


class DataTests(unittest.TestCase):
    def test_matches_only_the_current_or_previous_release_manifest(self):
        suite = "cesnet"
        previous = "bc36d1b7e0a11d3afea292f5b9f2c1b3deb5746ae7a97a51d6a5784507164cf0"
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "data" / suite
            shutil.copytree(suite_dir(suite), directory)
            with patch("teledet.data.asset_root", return_value=root):
                current = validate(suite)
                self.assertTrue(matches_data(suite, current, current))
                self.assertTrue(matches_data(suite, current, previous))
                self.assertFalse(matches_data(suite, current, "0" * 64))
                manifest = directory / "SHA256SUMS"
                original = manifest.read_bytes()
                for line in original.splitlines()[1:]:
                    digest, name = line.split(b"  ")
                    path = directory / name.decode("ascii")
                    with self.subTest(file=path.name):
                        content = path.read_bytes()
                        changed = b" " + content
                        path.write_bytes(changed)
                        self.assertRaisesRegex(ValueError, "SHA-256 mismatch", validate, suite)
                        replacement = sha256(changed).hexdigest().encode("ascii")
                        manifest.write_bytes(original.replace(line, replacement + b"  " + name))
                        altered = validate(suite)
                        self.assertFalse(matches_data(suite, altered, current))
                        self.assertFalse(matches_data(suite, altered, previous))
                        path.write_bytes(content)
                        manifest.write_bytes(original)

                manifest.write_bytes(original.rstrip(b"\n"))
                self.assertFalse(matches_data(suite, validate(suite), previous))
