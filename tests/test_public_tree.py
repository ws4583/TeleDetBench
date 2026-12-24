from pathlib import Path
import re
import unittest

from teledet.data import asset_root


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
        test_root = Path(__file__).resolve().parents[1]
        assets = asset_root()
        installed_root = assets.parent.parent if assets.name == "assets" else None
        roots = {test_root, installed_root or assets}
        matches = []
        for root in roots:
            for path in sorted(root.rglob("*")):
                relative = path.relative_to(root)
                if (not path.is_file() or any(part in {".git", ".venv", "build", "dist", "runs",
                                                       "__pycache__", ".pytest_cache"} or part.endswith(".egg-info")
                                              for part in relative.parts)):
                    continue
                # A local installer records the wheel's source path here.
                if (root == installed_root and len(relative.parts) == 2
                        and path.parent.name.endswith(".dist-info") and path.name == "direct_url.json"):
                    continue
                for text in (str(relative), path.read_text(encoding="utf-8")):
                    if match := forbidden.search(text):
                        matches.append((str(relative), match[0]))
        self.assertEqual(matches, [])
