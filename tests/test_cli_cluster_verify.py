import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from genosarc import __release__, __version__
from genosarc.cli import COMMANDS
from genosarc.archive_codec import make_blob, write_archive
from genosarc.cli import main as cli_main
from genosarc.cluster_tools import (
    _copy_region,
    fingerprint_model_main,
    read_fai,
    runtime_check_main,
    scan_fasta,
    write_fai,
)
from genosarc.codec_commands import MODEL_ASSET_SET_SHA256, MODEL_REVISION
from genosarc.fasta_codec import read_fasta_sample
from genosarc.probability_codec import PINNED_MODEL_REVISION, load_model_and_tokenizer
from genosarc.region_access import parse_region
from genosarc.verify import verify_structure


class CliClusterVerifyTest(unittest.TestCase):
    def test_cli_version(self) -> None:
        output = io.StringIO()
        with patch.object(sys, "argv", ["genosarc", "--version"]), contextlib.redirect_stdout(output):
            self.assertEqual(cli_main(), 0)
        self.assertEqual(output.getvalue().strip(), f"genosarc {__release__}")

    def test_release_acceptance_command_is_registered(self) -> None:
        self.assertEqual(
            COMMANDS["summarize-acceptance"],
            ("genosarc.acceptance", "main"),
        )

    def test_rc5_release_version(self) -> None:
        self.assertEqual(__version__, "1.0.0rc5")
        self.assertEqual(__release__, "1.0.0-rc5")
        self.assertEqual(PINNED_MODEL_REVISION, MODEL_REVISION)

    def test_muxi_launchers_include_bounded_startup_and_determinism(self) -> None:
        root = Path(__file__).resolve().parents[1]
        runtime = (root / "cluster/muxi_60x8/muxi_runtime_env.sh").read_text()
        launcher = (root / "cluster/muxi_60x8/run_muxi_60x8.sh").read_text()
        worker = (root / "cluster/muxi_60x8/run_one_chunk.sh").read_text()
        acceptance = (root / "release/muxi_acceptance_27mb/run_muxi_acceptance_27mb.sh").read_text()
        job = (root / "release/muxi_acceptance_27mb/run_muxi_acceptance_job.sh").read_text()
        fault_gate = (root / "release/muxi_acceptance_27mb/run_release_fault_gate.sh").read_text()
        self.assertIn('CUBLAS_WORKSPACE_CONFIG="${CUBLAS_WORKSPACE_CONFIG:-:4096:8}"', runtime)
        self.assertIn("PHASE_STARTUP_TIMEOUT_SECONDS", worker)
        self.assertIn("VERIFY_TIMEOUT_SECONDS", worker)
        self.assertIn("INDEX_TIMEOUT_SECONDS", worker)
        self.assertIn("GENOSARC_HEARTBEAT_DIR", worker)
        self.assertIn("worker_*_reported_failure", worker)
        self.assertIn("runtime_reports/rank${rank_tag}.json", launcher)
        self.assertIn("ROUNDTRIP_TIMEOUT_SECONDS", acceptance)
        self.assertIn('runtime_report.json', acceptance)
        self.assertIn('safe.directory="${REPO_ROOT}"', acceptance)
        self.assertIn("ACCEPTANCE_TOTAL_TIMEOUT_SECONDS", job)
        self.assertIn("terminate_child_group", job)
        for case in (
            "wrong_model_path",
            "insufficient_gpu_count",
            "gpu_api_hang",
            "model_load_hang",
            "wave_midrun_hang",
        ):
            self.assertIn(case, fault_gate)
        release_builder = (root / "release/build_frozen_release.sh").read_text()
        self.assertIn("--redact-path", release_builder)

    def test_fai_slice_across_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fasta = root / "input.fa"
            fasta.write_bytes(b">chr1 description\nACGTACGT\nNNac\n>chr2\nTTTT\nGG\n")
            records = scan_fasta(fasta)
            fai = root / "input.fa.fai"
            write_fai(fai, records)
            row = read_fai(fai)["chr1"]
            with fasta.open("rb") as handle:
                observed = _copy_region(handle, row, 3, 11)
            self.assertEqual(observed, b"TACGTNNa")

    def test_region_coordinate_conversion(self) -> None:
        self.assertEqual(parse_region("chr1:10-20", "1-based-inclusive"), ("chr1", 9, 20))
        self.assertEqual(parse_region("chr1:9-20", "0-based-half-open"), ("chr1", 9, 20))

    def test_model_loader_rejects_nonlocal_identifier_before_import(self) -> None:
        args = type("Args", (), {"model": "BGI-HangzhouAI/Genos-1.2B"})()
        with self.assertRaisesRegex(FileNotFoundError, "existing local directory"):
            load_model_and_tokenizer(args)

    def test_model_loader_rejects_unpinned_local_metadata_before_import(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "config.json").write_text("{}")
            args = type("Args", (), {"model": directory})()
            with self.assertRaisesRegex(ValueError, "metadata SHA256 mismatch"):
                load_model_and_tokenizer(args)

    def test_portable_model_fingerprint_redacts_local_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "model"
            model.mkdir()
            content = b"test-model-metadata\n"
            (model / "config.json").write_bytes(content)
            record = {
                "path": "config.json",
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            expected = hashlib.sha256(
                json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            output = root / "model_provenance.json"
            argv = [
                "genosarc fingerprint-model",
                "--model",
                str(model),
                "--expected",
                expected,
                "--output",
                str(output),
                "--redact-path",
            ]
            with patch.object(sys, "argv", argv), contextlib.redirect_stdout(
                io.StringIO()
            ):
                self.assertEqual(fingerprint_model_main(), 0)
            payload = json.loads(output.read_text())
            self.assertIsNone(payload["path"])
            self.assertTrue(payload["match"])

    def test_runtime_check_writes_machine_readable_report(self) -> None:
        class FakeTensor:
            def __add__(self, value):
                return self

            def cpu(self):
                return self

            def item(self):
                return 2

        fake_cuda = SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 1,
            get_device_name=lambda gpu: "MetaX C550",
            set_device=lambda gpu: None,
            synchronize=lambda: None,
        )
        fake_torch = SimpleNamespace(
            __version__="2.6.0+test",
            version=SimpleNamespace(cuda=None),
            cuda=fake_cuda,
            ones=lambda *args, **kwargs: FakeTensor(),
        )
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "runtime.json"
            requirements = Path(directory) / "requirements.txt"
            requirements.write_text("Brotli==1.2.1\n", encoding="utf-8")
            argv = [
                "genosarc check-runtime",
                "--expected-gpus",
                "1",
                "--requirements",
                str(requirements),
                "--output",
                str(report),
            ]
            with patch.dict(sys.modules, {"torch": fake_torch}), patch.object(
                sys, "argv", argv
            ), patch(
                "genosarc.cluster_tools.importlib_metadata.version",
                side_effect=lambda name: "1.2.1" if name == "Brotli" else "test",
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runtime_check_main(), 0)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["format"], "genosarc-runtime-report-v1")
            self.assertEqual(payload["genosarc_release"], "1.0.0-rc5")
            self.assertEqual(payload["gpus"], {"count": 1, "names": ["MetaX C550"]})
            self.assertEqual(payload["requirements"]["mismatches"], {})
            self.assertEqual(
                payload["requirements"]["versions"]["Brotli"],
                {"expected": "1.2.1", "observed": "1.2.1"},
            )

    def test_structural_verification_of_side_only_archive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fasta = root / "input.fa"
            fasta.write_bytes(b">n-only\nNNn\n")
            sample = read_fasta_sample(fasta, None)
            specs = [
                ("block_ranges", b"", "raw"),
                ("packed_anchors", b"", "raw"),
                ("block_index_compact", b"", "raw"),
                *(
                    (name, data, "raw")
                    for name, data in sample["side_streams"].items()
                    if name != "event_endings"
                ),
            ]
            blobs = {}
            blob_metadata = []
            for name, data, method in specs:
                metadata, payload = make_blob(name, data, method)
                blobs[name] = payload
                blob_metadata.append(metadata.__dict__)
            archive_metadata = {
                "format": "genosarc-gfarcb",
                "version": 1,
                "physical_format": "GFARC_BLOCK_V1-json-header",
                "model": {
                    "repository": "BGI-HangzhouAI/Genos-1.2B",
                    "revision": MODEL_REVISION,
                    "asset_set_sha256": MODEL_ASSET_SET_SHA256,
                },
                "codec": {
                    "profile": "speed-v1",
                    "alphabet": "ACGT",
                    "block_size": 4096,
                    "anchor_len": 64,
                    "cdf_bits": 12,
                    "temperature": 1.0,
                    "side_compression": "brotli_11",
                    "encode_mode": "batched-step-multigpu",
                    "per_gpu_batch": 320,
                    "workers": 1,
                    "scheduling": "contiguous-wave-v1",
                    "wave_batch_size": 320,
                    "deterministic": True,
                    "strict_deterministic": True,
                },
                "sample": {
                    "max_sequence_chars": None,
                    "total_sequence_chars": 3,
                    "acgt_bases": 0,
                    "n_bases": 3,
                    "other_bases": 0,
                    "lowercase_bases": 1,
                    "records": 1,
                    "seq_lines": 1,
                    "original_sha256": hashlib.sha256(sample["original"]).hexdigest(),
                    "acgt_sha256": hashlib.sha256(b"").hexdigest(),
                },
                "block_count": 0,
                "blocks": [],
                "blobs": blob_metadata,
                "encode_stats": {},
                "worker_stats": [],
            }
            archive = root / "side-only.gfarcb"
            write_archive(archive, archive_metadata, blobs)
            result = verify_structure(archive)
            self.assertEqual(result["stored_blob_checksums"], "pass")
            self.assertEqual(result["side_stream_counts"], "pass")


if __name__ == "__main__":
    unittest.main()
