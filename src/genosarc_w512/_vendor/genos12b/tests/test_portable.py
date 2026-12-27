"""Packaging checks; optional real CPU codec tests use a tiny random checkpoint."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import codec  # noqa: E402


def copy_bundle(destination):
    shutil.copytree(ROOT, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


class PackagingTests(unittest.TestCase):
    def test_fasta_layout_and_chain_boundaries(self):
        from fasta_adapter import make_plan, read_sample, side_sample, validate_plan
        original = b"\n>first trailing  \r\nAcG\nTNNacgt\r\n\n>empty\n>last\r\nRyn"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.fa"
            source.write_bytes(original)
            sample = read_sample(source)
            plan = make_plan(sample["runs"], 8, 4608, 1048576)
            validate_plan(plan, sample["runs"], len(sample["acgt"]), 1048576)
            self.assertEqual(codec.engine.layout.reconstruct_full_fasta(
                sample["acgt"], side_sample(sample["side_streams"], sample["total_sequence_chars"]),
            ), original)

    def test_relative_fingerprint_survives_copy_and_detects_changes(self):
        before = codec.portable_fingerprint()
        self.assertTrue(all(key.startswith("bundle/") for key in before))
        with tempfile.TemporaryDirectory() as tmp:
            moved = Path(tmp) / "moved bundle"
            copy_bundle(moved)
            query = "import runpy,json,sys; m=runpy.run_path(sys.argv[1]); print(json.dumps(m['portable_fingerprint']()))"
            def fingerprint():
                return json.loads(subprocess.check_output(
                    [sys.executable, "-c", query, str(moved / "codec.py")], text=True,
                ))
            self.assertEqual(before, fingerprint())
            with (moved / "lib/frozen/fasta_adapter.py").open("a") as handle:
                handle.write("\n# changed for integrity test\n")
            self.assertNotEqual(before, fingerprint())

    def test_legacy_requires_complete_file_set(self):
        paths = list((ROOT / "lib/rolling/src").glob("*.py"))
        paths += list((ROOT / "lib/frozen").glob("*.py"))
        paths += [ROOT / "lib/frozen/run_muxi8_p4.sh"]
        paths += [ROOT / "lib/rc5/src/genosarc" / name for name in (
            "fasta_codec.py", "fasta_input.py", "probability_codec.py", "range_codec.py",
        )]
        recorded = {"/old/location/" + path.name: codec.engine.file_sha(path) for path in paths}
        self.assertEqual(recorded, codec.legacy_fingerprint(recorded))
        broken = dict(recorded)
        broken.pop(next(iter(broken)))
        with self.assertRaises(ValueError):
            codec.legacy_fingerprint(broken)

    def test_shell_help_works_without_muxi_or_model(self):
        for name in ("encode.sh", "decode.sh"):
            output = subprocess.check_output(["bash", str(ROOT / name), "--help"], text=True)
            self.assertIn("OUTPUT_DIRECTORY", output)

    def test_muxi_exports_equal_validated_launcher(self):
        def exports(path):
            baseline = path.read_text().split("\nset -u", 1)[0]
            return [line for line in baseline.splitlines() if line.startswith("export ")]
        original = exports(ROOT / "lib/frozen/run_muxi8_p4.sh")
        actual = exports(ROOT / "run_common.sh")
        self.assertEqual(actual[:len(original)], original)


@unittest.skipUnless(os.environ.get("GENOSARC_TEST_TINY_MODEL") == "1", "set GENOSARC_TEST_TINY_MODEL=1 with torch 2.5+/Transformers 4.52.4")
class TinyModelTests(unittest.TestCase):
    def checkpoint(self, path):
        import torch
        from tokenizers import Tokenizer, models
        from transformers import MixtralConfig, MixtralForCausalLM, PreTrainedTokenizerFast
        torch.set_num_threads(1)
        torch.manual_seed(1215)
        config = MixtralConfig(
            vocab_size=16, hidden_size=16, intermediate_size=24, num_hidden_layers=2,
            num_attention_heads=2, num_key_value_heads=1, num_local_experts=2,
            num_experts_per_tok=1, sliding_window=None, max_position_embeddings=256,
            rope_theta=50000000.0,
        )
        config._attn_implementation = "sdpa"
        MixtralForCausalLM(config).eval().save_pretrained(path)
        tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0, "A": 1, "C": 2, "G": 3, "T": 4}, unk_token="[UNK]"))
        PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="[UNK]").save_pretrained(path)

    def run_codec(self, entry, command, model, output, extra=(), check=True):
        args = [sys.executable, str(entry), command, "--model", str(model), "--out-dir", str(output),
                "--workers", "2", "--per-gpu-batch", "2", "--device", "cpu", "--dtype", "fp32",
                "--block-size", "4", "--kv-window", "3", "--warmup-bases", "5",
                "--side-compression", "zlib9", "--progress-every-waves", "0", *map(str, extra)]
        return subprocess.run(args, env=dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1"),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=check)

    def test_move_bundle_model_archive_delete_source_and_independently_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package, model, source = root / "package", root / "model", root / "source.fa"
            copy_bundle(package)
            self.checkpoint(model)
            original = b">real trailing  \r\nACGTacgtACGT\n" + b"NACGT" * 7 + b"\r\n>empty\n>nonly\r\nNn\n>last\r\nT"
            source.write_bytes(original)
            encoded = root / "encoded"
            self.run_codec(package / "codec.py", "encode", model, encoded, ("--fasta", source))
            archive = root / "renamed archive.gfra1"
            (encoded / "full_fasta.gfra1").rename(archive)
            shutil.rmtree(encoded)
            source.unlink()
            moved, moved_model = root / "moved package", root / "moved model"
            package.rename(moved)
            model.rename(moved_model)
            decoded = root / "decoded"
            self.run_codec(moved / "codec.py", "decode", moved_model, decoded, ("--archive", archive))
            self.assertEqual((decoded / "decoded.fa").read_bytes(), original)
            summary = json.loads((decoded / "decode_summary.json").read_text())
            self.assertTrue(summary["full_fasta_roundtrip_ok"])
            self.assertTrue(summary["cdf_transcript_identical"])
            with (moved / "encode.sh").open("a") as handle:
                handle.write("\n# changed after encoding\n")
            rejected = self.run_codec(moved / "codec.py", "decode", moved_model, root / "rejected",
                                      ("--archive", archive), check=False)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("implementation changed since encoding", rejected.stdout)
            self.assertFalse((root / "rejected/decoded.fa").exists())

    def test_legacy_archive_decodes_with_all_original_hash_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, source = root / "model", root / "source.fa"
            self.checkpoint(model)
            original = b">legacy\r\nACGTNacgt\n>empty\n>last\nT"
            source.write_bytes(original)
            encoded = root / "old"
            self.run_codec(ROOT / "lib/frozen/full_fasta_p4.py", "encode", model, encoded,
                           ("--fasta", source))
            source.unlink()
            decoded = root / "new"
            self.run_codec(ROOT / "codec.py", "decode", model, decoded,
                           ("--archive", encoded / "full_fasta.gfra1"))
            self.assertEqual((decoded / "decoded.fa").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
