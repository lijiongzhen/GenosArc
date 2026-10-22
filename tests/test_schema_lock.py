import hashlib
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SchemaLockTest(unittest.TestCase):
    def test_locked_files_match_recorded_sha256(self) -> None:
        lock = json.loads((ROOT / "schemas/SCHEMA_LOCK.json").read_text(encoding="utf-8"))
        for relative, expected in lock["files"].items():
            observed = hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
            self.assertEqual(observed, expected, relative)

