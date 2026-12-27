"""Optional real W512 CPU roundtrip of the new scheduling adapter, not Genos results."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from genosarc_w512 import cli


@unittest.skipUnless(os.environ.get("GENOSARC_TEST_TINY_MODEL") == "1", "optional real tiny-model codec test")
class PortableRoundtripTests(unittest.TestCase):
    def checkpoint(self, path):
        import torch
        from tokenizers import Tokenizer, models
        from transformers import MixtralConfig, MixtralForCausalLM, PreTrainedTokenizerFast
        torch.set_num_threads(1)
        torch.manual_seed(512)
        config = MixtralConfig(vocab_size=16, hidden_size=16, intermediate_size=24,
                               num_hidden_layers=2, num_attention_heads=2, num_key_value_heads=1,
                               num_local_experts=2, num_experts_per_tok=1,
                               sliding_window=None, max_position_embeddings=2048, rope_theta=50000000.0)
        config._attn_implementation = "sdpa"
        MixtralForCausalLM(config).eval().save_pretrained(path)
        tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0, "A": 1, "C": 2, "G": 3, "T": 4}, unk_token="[UNK]"))
        PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="[UNK]").save_pretrained(path)

    def run_codec(self, root, profile, action, model, output, source, batch=2, check=True):
        command = [sys.executable, str(root / "portable_codec.py"), action,
                   "--profile", profile, "--model", str(model), "--out-dir", str(output),
                   "--workers", "1", "--per-gpu-batch", str(batch), "--gpu-ids", "0",
                   "--device", "cpu", "--dtype", "fp32", "--progress-every-waves", "0",
                   "--archive" if action == "decode" else "--fasta", str(source)]
        return subprocess.run(command, env=dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
                                                CUDA_VISIBLE_DEVICES=""), capture_output=True,
                              text=True, check=check)

    def roundtrip(self, profile):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "package"
            shutil.copytree(cli.ROOT, package, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            model, source = root / "model", root / "input.fa"
            self.checkpoint(model)
            original = b">main  \r\n" + b"AcGT" * 280 + b"\nNNRY\n>empty\n>last\nacGTN"
            source.write_bytes(original)
            encoded = root / "encoded"
            result = self.run_codec(package, profile, "encode", model, encoded, source)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            archive = root / "archive.gfra1"
            (encoded / "full_fasta.gfra1").rename(archive)
            source.unlink()
            shutil.rmtree(encoded)
            moved = root / "moved package"
            package.rename(moved)
            decoded = root / "decoded"
            result = self.run_codec(moved, profile, "decode", model, decoded, archive)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((decoded / "decoded.fa").read_bytes(), original)
            report = json.loads((decoded / "decode_summary.json").read_text())
            self.assertTrue(report["cdf_transcript_identical"])
            self.assertTrue(report["full_fasta_roundtrip_ok"])
            rejected = self.run_codec(moved, profile, "decode", model, root / "bad_batch", archive,
                                      batch=1, check=False)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("per_gpu_batch must match", rejected.stderr)
            self.assertFalse((root / "bad_batch/decoded.fa").exists())

    def test_genos12b_adapter(self):
        self.roundtrip("genos12b")

    def test_genos10b_adapter(self):
        self.roundtrip("genos10b")


if __name__ == "__main__":
    unittest.main()
