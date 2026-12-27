from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from genosarc_w512 import cli

REPO = Path(__file__).resolve().parents[1]


def archive(path, meta, payload=b""):
    raw = json.dumps(meta).encode()
    path.write_bytes(cli.MAGIC + struct.pack("<Q", len(raw)) + raw + payload)


class ReleaseTests(unittest.TestCase):
    def test_freeze_and_all_historical_sources(self):
        manifest = cli.check_release()
        self.assertEqual(manifest["historical_source_audit"]["experiments"], 46)
        audit = json.loads((REPO / "evidence/source_compatibility.json").read_text())
        self.assertEqual(len(audit["experiments"]), 46)
        for row in audit["experiments"]:
            root = cli.ROOT / "_vendor" / row["profile"]
            self.assertTrue(row["source_files_verified"] >= 18)
            for relative, expected in row["implementation_sha256"].items():
                self.assertEqual(cli.sha256(root / relative), expected)

    def test_archive_header_rejects_truncated_or_unbounded_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.gfra1"
            for raw in (b"wrong", cli.MAGIC + b"abc", cli.MAGIC + struct.pack("<Q", 2**63)):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    cli.read_header(path)
            archive(path, {"a": 1})
            self.assertEqual(cli.read_header(path), {"a": 1})

    def test_exact_manuscript_parameters_and_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for profile, batch in cli.PROFILES.items():
                command = cli.codec_command("encode", profile, root, root / "a.fa", root / "out", 4096)
                self.assertEqual(command[command.index("--per-gpu-batch") + 1], str(batch))
                self.assertEqual(command[command.index("--kv-window") + 1], "512")
                self.assertEqual("--target-chain-bases" in command, profile == "genos10b")

    def test_archive_profile_identifies_and_rejects_parameter_changes(self):
        codec = dict(kv_window=512, block_size=512, warmup_bases=1024, cdf_bits=12,
                     workers=8, device="cuda", dtype="bf16", gpu_ids=cli.GPU_IDS,
                     side_compression="brotli_11", temperature=1.0, cdf_tie_eps=0.0,
                     deterministic=False, strict_deterministic=False, base_token_ids=None)
        for profile, batch in cli.PROFILES.items():
            codec["per_gpu_batch"] = batch
            codec["target_chain_bases"] = 16384 if profile == "genos10b" else None
            self.assertEqual(cli.archive_profile(dict(codec=codec)), profile)
        codec["kv_window"] = 256
        with self.assertRaises(ValueError):
            cli.archive_profile(dict(codec=codec))

    def test_existing_output_and_model_mismatch_fail_before_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "a.fa", root / "output"
            source.write_text(">x\nACGT\n")
            output.mkdir()
            code = cli.main(["encode", str(source), str(output), "--model", str(root)])
            self.assertNotEqual(code, 0)
            self.assertEqual(list(output.iterdir()), [])
            (root / "config.json").write_text("{}")
            with self.assertRaises(ValueError):
                cli.check_model("genos12b", root, full=False)

    def test_bytewise_comparison_including_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "a", root / "b"
            a.write_bytes(b">x\r\nAcGT\nN")
            shutil.copyfile(a, b)
            self.assertTrue(cli.verify_source(a, b))
            b.write_bytes(b">x\nACGT\nN")
            with self.assertRaises(ValueError):
                cli.verify_source(a, b)

    def test_relocation_and_tampering_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moved = root / "a moved package" / "genosarc_w512"
            shutil.copytree(cli.ROOT, moved, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            env = dict(os.environ, PYTHONPATH=str(moved.parent))
            args = [sys.executable, "-m", "genosarc_w512", "check-release"]
            self.assertEqual(subprocess.run(args, env=env, capture_output=True).returncode, 0)
            with (moved / "_vendor/genos12b/codec.py").open("a") as handle:
                handle.write("\n# integrity test\n")
            result = subprocess.run(args, env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"release contents changed", result.stderr)


if __name__ == "__main__":
    unittest.main()
