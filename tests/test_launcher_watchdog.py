import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUN_ONE = ROOT / "cluster/muxi_60x8/run_one_chunk.sh"


class LauncherWatchdogTest(unittest.TestCase):
    def test_missing_first_wave_is_terminated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "chunk_manifest.tsv").write_text(
                "\t".join(
                    [
                        "chunk_id",
                        "contig",
                        "contig_length",
                        "start0",
                        "end0",
                        "length",
                        "region",
                        "source_fasta",
                        "source_fai",
                        "chunk_fasta",
                        "case_dir",
                    ]
                )
                + "\n"
                + "0\tchr1\t4\t0\t4\t4\tchr1:1-4\tsource.fa\tsource.fai\t"
                "chunks/chunk00000.fa\tcases/chunk00000\n",
                encoding="utf-8",
            )
            fake = root / "fake_genosarc.sh"
            fake.write_text(
                """#!/bin/bash
set -eu
command=$1
shift
if [[ "${command}" == "slice-fasta" ]]; then
    output=""
    while (( $# )); do
        if [[ "$1" == "--output" ]]; then shift; output=$1; fi
        shift
    done
    mkdir -p "$(dirname "${output}")"
    printf '>chr1:1-4\\nACGT\\n' > "${output}"
    exit 0
fi
if [[ "${command}" == "compress" ]]; then
    echo '[MODEL_LOAD] fake process deliberately emits no completed wave'
    sleep 30
    exit 0
fi
exit 0
""",
                encoding="utf-8",
            )
            fake.chmod(0o755)
            source = root / "source.fa"
            source.write_text(">chr1\nACGT\n", encoding="utf-8")
            environment = {
                **os.environ,
                "GENOSARC_BIN": str(fake),
                "OUT_ROOT": str(root),
                "MODEL": str(root / "model"),
                "SOURCE_FASTA": str(source),
                "CHUNK_ID": "0",
                "CHUNK_TIMEOUT_SECONDS": "30",
                "PHASE_STARTUP_TIMEOUT_SECONDS": "2",
                "STALL_TIMEOUT_SECONDS": "20",
                "WATCHDOG_POLL_SECONDS": "1",
                "KILL_GRACE_SECONDS": "1",
                "ABORT_KILL_GRACE_SECONDS": "1",
            }
            started = time.monotonic()
            result = subprocess.run(
                [str(RUN_ONE), "0"],
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=15,
            )
            elapsed = time.monotonic() - started
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertLess(elapsed, 10)
            status = (root / "cases/chunk00000/case_status.txt").read_text()
            self.assertIn("reason=startup_timeout", status)
            self.assertIn("roundtrip_ok=false", status)
            log = (root / "cases/chunk00000/run.log").read_text()
            self.assertIn("first_wave_timeout=2s", log)


if __name__ == "__main__":
    unittest.main()
