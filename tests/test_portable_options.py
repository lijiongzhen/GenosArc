import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genosarc_w512 import cli


class PortableOptionTests(unittest.TestCase):
    def arguments(self, *options):
        return cli.parser().parse_args(["encode", "input.fa", "output", "--model", "model", *options])

    def test_default_manuscript_stays_fixed(self):
        args = self.arguments()
        options = cli.execution_options(args, "genos12b")
        self.assertEqual(options, dict(mode="manuscript", batch=4608, gpu_ids=cli.GPU_IDS, dtype="bf16"))
        args.batch = 16
        with self.assertRaises(ValueError):
            cli.execution_options(args, "genos12b")

    def test_single_gpu_and_configurable_batch(self):
        args = self.arguments("--mode", "portable", "--batch", "16", "--gpu-ids", "0")
        options = cli.execution_options(args, "genos12b")
        self.assertEqual(options["batch"], 16)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            command = cli.codec_command("encode", "genos12b", root, root / "a", root / "b", 4096, **options)
        self.assertIn("portable_codec.py", command[2])
        self.assertEqual(command[command.index("--workers") + 1], "1")
        self.assertEqual(command[command.index("--per-gpu-batch") + 1], "16")
        self.assertNotIn("--target-chain-bases", command)

    def test_scheduler_visible_devices_and_multiple_gpus(self):
        with patch.dict(os.environ, CUDA_VISIBLE_DEVICES="1,3"):
            options = cli.execution_options(self.arguments("--mode", "portable"), "genos10b")
        self.assertEqual(options["gpu_ids"], "1,3")
        self.assertEqual(options["batch"], 16)

    def test_bad_batch_and_gpu_ids(self):
        for value in (0, -1):
            args = self.arguments("--mode", "portable", "--batch", str(value))
            with self.assertRaises(ValueError):
                cli.execution_options(args, "genos12b")
        for value in ("", "0,0", "-1", "0,", "all"):
            with self.assertRaises(ValueError):
                cli.gpu_list(value)

    def test_portable_archives_identify_profile_by_model_and_strategy(self):
        codec = dict(kv_window=512, block_size=512, warmup_bases=1024, cdf_bits=12,
                     workers=1, device="cuda", dtype="bf16", gpu_ids="0", per_gpu_batch=16,
                     side_compression="brotli_11", temperature=1.0, cdf_tie_eps=0.0,
                     deterministic=False, strict_deterministic=False, base_token_ids=None)
        header = dict(codec=codec, implementation_fingerprint={cli.PORTABLE_MARKER: "example"},
                      model_fingerprint=cli.model_assets("genos12b"))
        self.assertEqual(cli.archive_mode(header), "portable")
        self.assertEqual(cli.archive_profile(header), "genos12b")
        args = cli.parser().parse_args(["decode", "a.gfra1", "output", "--model", "model"])
        self.assertEqual(cli.execution_options(args, "genos12b", header)["batch"], 16)
        args.batch = 8
        with self.assertRaises(ValueError):
            cli.execution_options(args, "genos12b", header)
        args.batch = None
        args.mode = "manuscript"
        with self.assertRaises(ValueError):
            cli.execution_options(args, "genos12b", header)


if __name__ == "__main__":
    unittest.main()
