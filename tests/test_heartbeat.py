import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genosarc.heartbeat import write_worker_heartbeat


class HeartbeatTest(unittest.TestCase):
    def test_disabled_without_directory(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(
                write_worker_heartbeat("encode", "worker_start", 0, "0", 1)
            )

    def test_atomic_worker_state_is_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"GENOSARC_HEARTBEAT_DIR": directory}):
                path = write_worker_heartbeat(
                    "encode", "model_load_start", 2, "5", 3
                )
                self.assertEqual(path, Path(directory) / "worker_002.json")
                write_worker_heartbeat(
                    "encode", "wave_complete", 2, "5", 1001, wave_index=1
                )

            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["format"], "genosarc-heartbeat-v1")
            self.assertEqual(payload["event"], "wave_complete")
            self.assertEqual(payload["sequence"], 1001)
            self.assertEqual(payload["details"]["wave_index"], 1)
            self.assertFalse(list(Path(directory).glob("*.tmp.*")))


if __name__ == "__main__":
    unittest.main()
