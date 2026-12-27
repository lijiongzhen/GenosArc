"""Focused integration checks for the new FASTA wrapper and schedule."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import fasta_adapter as adapter
import full_fasta_p4 as codec
from prepare_p4_input import prepare, selected_interval


class AdapterTests(unittest.TestCase):
    def test_byte_layout_and_continuous_coordinates(self):
        content = b"\n>one description  \r\nAcG\nTNNacgt\r\n\n>empty\n>last\r\nRyn"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.fa"
            path.write_bytes(content)
            sample = adapter.read_sample(path)
            self.assertEqual(sample["runs"], [
                dict(record=0, start=0, end=4, acgt_start=0),
                dict(record=0, start=6, end=10, acgt_start=4),
            ])
            restored = adapter.layout.reconstruct_full_fasta(
                sample["acgt"], adapter.side_sample(sample["side_streams"], sample["total_sequence_chars"]),
            )
            self.assertEqual(restored, content)

    def test_randomized_plans_cover_each_run_without_crossing_gaps(self):
        rng = random.Random(1211)
        for _ in range(100):
            runs, cursor, coordinate = [], 0, 0
            for _ in range(rng.randint(1, 25)):
                n = rng.randint(1, 300)
                runs.append(dict(record=0, start=coordinate, end=coordinate+n, acgt_start=cursor))
                cursor += n
                coordinate += n + rng.randint(1, 30)
            limit = rng.randint(2, 100)
            batch = rng.randint(1, 30)
            plan = adapter.make_plan(runs, workers=8, batch=batch, position_limit=limit)
            self.assertEqual(sum(chain["length"] for chain in plan), cursor)
            self.assertLessEqual(max(chain["length"] for chain in plan), limit)
            self.assertEqual(plan, adapter.make_plan(runs, 8, batch, limit))
            broken = [dict(chain) for chain in plan]
            broken[0]["acgt_start"] += 1
            with self.assertRaises(ValueError):
                adapter.validate_plan(broken, runs, cursor, limit)

    def test_single_run_keeps_original_assigned_rule(self):
        runs = [dict(record=0, start=0, end=29, acgt_start=0)]
        plan = adapter.make_plan(runs, 1, 3, 100)
        self.assertEqual([(chain["acgt_start"], chain["length"]) for chain in plan], [(0, 9), (9, 10), (19, 10)])

    def test_fixed_target_chain_does_not_cross_runs(self):
        runs = [
            dict(record=0, start=0, end=40000, acgt_start=0),
            dict(record=1, start=0, end=25000, acgt_start=40000),
        ]
        plan = adapter.make_plan(runs, 8, 768, 1048576, 16384)
        self.assertEqual(sum(chain["length"] for chain in plan), 65000)
        self.assertEqual(max(chain["length"] for chain in plan), 16384)
        self.assertEqual(min(chain["length"] for chain in plan), 7232)
        self.assertEqual([chain["record"] for chain in plan], [0, 0, 0, 1, 1])
        adapter.validate_plan(plan, runs, 65000, 1048576)

    def test_invalid_input_and_size_limit_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.fa"
            for content in (b">same\nACGT\n>same\nA\n", b">x\nAC GT\n", b">x\nA\rC\n"):
                path.write_bytes(content)
                with self.assertRaises(ValueError):
                    adapter.read_sample(path)
            path.write_bytes(b">valid\nACGT\n")
            with self.assertRaises(ValueError):
                adapter.read_sample(path, max_input_bytes=2)

    def test_prepare_uses_source_intervals_and_explicit_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.fa"
            source.write_bytes(b">one\nACGTNNacgt\n>two\nTTTTAAAA\n")
            output = root / "fixture.fa"
            prepare(source, output, bases=7, contig="one", start=3)
            sample = adapter.read_sample(output)
            self.assertEqual(sample["records"], 7)
            self.assertTrue(output.read_bytes().startswith(b">p4_real_0 source=one:3-9\nGTNNacg\n"))
            manifest = json.loads(output.with_suffix(".manifest.json").read_text())
            self.assertEqual(manifest["selected_intervals"], [dict(
                record="one", start_1based=3, end_1based=9,
                sequence_sha256=hashlib.sha256(b"GTNNacg").hexdigest(),
            )])
            self.assertGreater(len(sample["n_positions"]), 0)
            self.assertIn(2, sample["event_endings"])
            self.assertEqual(sample["event_endings"][-1], 0)
            with self.assertRaises(FileExistsError):
                prepare(source, output, bases=7, contig="one", start=3)

    def test_reference_interval_indexed_streamed_and_gzip_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            for ending in (b"\n", b"\r\n"):
                with self.subTest(ending=ending):
                    source = Path(tmp) / "source.fa"
                    header = b">one" + ending
                    content = header + ending.join([b"ACGT", b"NNac", b"gt", b">two", b"TT"]) + ending
                    source.write_bytes(content)
                    compressed = source.with_suffix(".fa.gz")
                    with gzip.open(compressed, "wb") as handle:
                        handle.write(content)
                    index = source.with_suffix(".fa.fai")
                    index.unlink(missing_ok=True)
                    self.assertEqual(selected_interval(source, "one", 3, 7), b"GTNNacg")
                    self.assertEqual(selected_interval(compressed, "one", 3, 7), b"GTNNacg")
                    index.write_text(f"one\t10\t{len(header)}\t4\t{4 + len(ending)}\n")
                    self.assertEqual(selected_interval(source, "one", 3, 7), b"GTNNacg")
                    self.assertEqual(selected_interval(source, "one", 9, 2), b"gt")
                    self.assertEqual(selected_interval(source, "one", 1, 10), b"ACGTNNacgt")
                    for contig, start, bases in [("one", 9, 3), ("absent", 1, 1), ("one", 0, 1)]:
                        for path in (source, compressed):
                            with self.assertRaises(ValueError):
                                selected_interval(path, contig, start, bases)

    def test_muxi_environment_block_matches_project_baseline(self):
        instructions = (codec.RELEASE.parents[1] / "AGENTS.md").read_text()
        block = instructions.split("```bash\n", 1)[1].split("```", 1)[0].strip()
        script = (Path(__file__).parent / "run_muxi8_p4.sh").read_text()
        actual = script[script.index("export MACA_PATH="):script.index("\nset -u")].strip()
        self.assertEqual(actual, block)


@unittest.skipUnless(os.environ.get("P4_TEST_TINY_MODEL") == "1", "set P4_TEST_TINY_MODEL=1 with a compatible CPU torch/HF runtime")
class TinyModelIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import torch
        torch.set_num_threads(1)

    def make_checkpoint(self, path):
        import torch
        from tokenizers import Tokenizer, models
        from transformers import MixtralConfig, MixtralForCausalLM, PreTrainedTokenizerFast
        torch.manual_seed(1211)
        config = MixtralConfig(
            vocab_size=16, hidden_size=16, intermediate_size=24, num_hidden_layers=2,
            num_attention_heads=2, num_key_value_heads=1, num_local_experts=2,
            num_experts_per_tok=1, sliding_window=None, max_position_embeddings=256,
            rope_theta=50000000.0,
        )
        config._attn_implementation = "sdpa"
        model = MixtralForCausalLM(config).eval()
        model.save_pretrained(path)
        tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0, "A": 1, "C": 2, "G": 3, "T": 4}, unk_token="[UNK]"))
        PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="[UNK]").save_pretrained(path)

    def test_independent_decode_without_source_and_corrupt_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, output, source = root / "model", root / "out", root / "source.fa"
            self.make_checkpoint(model)
            # Many short runs force multiple fixed-shape groups and dummy lanes.
            original = b">real trailing  \r\nACGTacgtACGT\n" + b"NACGT" * 7 + b"\r\n>empty\n>nonly\r\nNn\n>last\r\nT"
            source.write_bytes(original)
            common = ["--model", str(model), "--out-dir", str(output), "--workers", "2",
                      "--per-gpu-batch", "2", "--device", "cpu", "--dtype", "fp32",
                      "--block-size", "4", "--kv-window", "3", "--warmup-bases", "5",
                      "--side-compression", "zlib9", "--progress-every-waves", "0"]
            command = [sys.executable, str(Path(codec.__file__))]
            env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
            subprocess.run(command + ["encode"] + common + ["--fasta", str(source)], env=env, check=True)
            source.unlink()
            subprocess.run(command + ["decode"] + common + ["--archive", str(output / codec.ARCHIVE_NAME)], env=env, check=True)
            self.assertEqual((output / "decoded.fa").read_bytes(), original)
            summary = json.loads((output / "decode_summary.json").read_text())
            self.assertTrue(summary["cdf_transcript_identical"])
            self.assertTrue(summary["metrics"]["state_lifecycle_verified"])
            source.write_bytes(original)
            subprocess.run(command + ["verify"] + common + ["--fasta", str(source)], env=env, check=True)
            self.assertTrue(json.loads((output / "p4_summary.json").read_text())["bytewise_cmp_ok"])
            corrupt = bytearray((output / codec.ARCHIVE_NAME).read_bytes())
            corrupt[-1] ^= 1
            broken = root / "broken.gfra1"
            broken.write_bytes(corrupt)
            with self.assertRaises(ValueError):
                codec.load_archive(broken)


if __name__ == "__main__":
    unittest.main()
