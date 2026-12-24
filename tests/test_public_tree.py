import os
from pathlib import Path
import re
import unittest

from teledet import data


SOURCE_OUTPUTS = {".git", ".venv", "build", "dist", "runs", ".pytest_cache"}
INSTALLER_RECORDS = {"direct_url.json", "RECORD", "INSTALLER"}


def public_roots():
    checkout = Path(__file__).resolve().parents[1]
    assets = data.asset_root()
    package = Path(data.__file__).resolve().parent
    if (checkout / "src/teledet").is_dir() and checkout != assets:
        yield checkout, "source"
    if assets == package / "assets":
        yield package, "package"
        for metadata in sorted(package.parent.glob("teledetbench-*.dist-info")):
            if metadata.is_dir():
                yield metadata, "metadata"
    else:
        yield assets, "source"


class PublicTreeTests(unittest.TestCase):
    def test_no_private_contact_details(self):
        forbidden = re.compile(
            r"""
              /(?:home|storage\d*|root)(?=/|$|[\s'"`])
            | \b(?:\d{1,3}\.){3}\d{1,3}\b
            | \b[\w-]+\.(?:internal|localdomain)\b
            | [\w.!#$%&'*+/=?^`{|}~-]+@(?:[\w-]+\.)+[\w-]+(?<!\.invalid)(?![\w-]|\.[\w-])
            | [\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7ff\uffa0-\uffdc]
            """,
            re.IGNORECASE | re.VERBOSE,
        )
        self.scan_tree(forbidden)

    def test_no_identifying_fields(self):
        identifiers = (
            "source_key", "source_episode_id", "institution", "date", "slice", "od",
            "od_pair", "week", "week_index", "series_row", "slot_window",
            "selection_sha256", "selection_hash", "realized", "original_values",
            "target_values", "hidden_values",
        )
        fields = "|".join(identifiers)
        forbidden = re.compile(rf"""["'](?:{fields})["']\s*:""", re.IGNORECASE)
        self.scan_tree(forbidden)

    def scan_tree(self, forbidden):
        matches = []
        for root, kind in public_roots():
            source = kind == "source"
            base = root if source else root.parent
            for directory, dirs, files in os.walk(root):
                dirs[:] = sorted(name for name in dirs if name != "__pycache__"
                                 and not (source and (name in SOURCE_OUTPUTS or name.endswith(".egg-info"))))
                for name in sorted(files):
                    path = Path(directory) / name
                    if kind == "metadata" and path.parent == root and name in INSTALLER_RECORDS:
                        continue
                    relative = path.relative_to(base).as_posix()
                    for content in (relative, path.read_text(encoding="utf-8")):
                        if match := forbidden.search(content):
                            matches.append((relative, match[0]))
        self.assertEqual(matches, [])
