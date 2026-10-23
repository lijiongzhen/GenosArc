import os
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
JOB = ROOT / "release/muxi_acceptance_27mb/run_muxi_acceptance_job.sh"


class JobLifecycleTest(unittest.TestCase):
    def _write_core(self, root: Path, body: str) -> Path:
        core = root / "fake_core.sh"
        core.write_text("#!/bin/bash\nset -u\n" + body, encoding="utf-8")
        core.chmod(0o755)
        return core

    def test_successful_core_returns_and_records_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            core = self._write_core(root, "echo fake-success\nexit 0\n")
            output = root / "output"
            result = subprocess.run(
                [str(JOB)],
                env={
                    **os.environ,
                    "OUT_ROOT": str(output),
                    "ACCEPTANCE_CORE": str(core),
                    "ACCEPTANCE_TOTAL_TIMEOUT_SECONDS": "10",
                    "TERMINATION_GRACE_SECONDS": "1",
                    "LAUNCHER_POLL_SECONDS": "1",
                },
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual((output / "launcher_exit_code.txt").read_text().strip(), "0")
            self.assertEqual((output / "launcher_state.txt").read_text().strip(), "COMPLETE")
            self.assertTrue((output / "launcher_finished.txt").is_file())

    def test_total_timeout_kills_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            core = self._write_core(
                root,
                "trap '' TERM\necho $$ > \"${OUT_ROOT}/fake_core.pid\"\nsleep 30\n",
            )
            output = root / "output"
            started = time.monotonic()
            result = subprocess.run(
                [str(JOB)],
                env={
                    **os.environ,
                    "OUT_ROOT": str(output),
                    "ACCEPTANCE_CORE": str(core),
                    "ACCEPTANCE_TOTAL_TIMEOUT_SECONDS": "2",
                    "TERMINATION_GRACE_SECONDS": "1",
                    "LAUNCHER_POLL_SECONDS": "1",
                },
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=12,
            )
            elapsed = time.monotonic() - started
            self.assertEqual(result.returncode, 124, result.stdout)
            self.assertLess(elapsed, 8)
            self.assertEqual((output / "launcher_exit_code.txt").read_text().strip(), "124")
            failure = (output / "launcher_failure.txt").read_text()
            self.assertIn("reason=total_timeout_2s", failure)
            failure_status = json.loads((output / "failure_status.json").read_text())
            self.assertEqual(failure_status["phase"], "LAUNCHER")
            self.assertEqual(failure_status["process_group_reaped"], "true")
            core_pid = (output / "fake_core.pid").read_text().strip()
            self.assertNotEqual(
                subprocess.run(
                    ["kill", "-0", core_pid],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ).returncode,
                0,
            )


if __name__ == "__main__":
    unittest.main()
