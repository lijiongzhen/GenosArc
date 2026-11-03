import contextlib
import copy
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import sys
import struct
import tempfile
import unittest
from unittest.mock import patch

from genosarc.archive_codec import MAGIC, MAGIC_V2, load_raw_blobs, raw_side_sample, read_archive, write_archive
from genosarc.chunk_index import scan_boundary_positions
from genosarc.cluster_tools import _copy_region, scan_fasta
from genosarc.codec_commands import compress_main, decompress_main
from genosarc.fasta_codec import read_fasta_sample, read_legacy_fasta_sample, reconstruct_full_fasta, validate_fasta_side_sample
from genosarc.fasta_input import iter_fasta_lines
from genosarc.region_access import reconstruct_unit
from genosarc.verify import verify_structure
from validation.fasta_boundaries.cases import cases, manifest
from validation.fasta_boundaries.run_cpu_validation import check_case, randomized_checks


ROOT = Path(__file__).resolve().parents[1]


class FastaBoundaryTest(unittest.TestCase):
    def test_manifest_freezes_original_input_bytes(self) -> None:
        locked = json.loads((ROOT / "validation/fasta_boundaries/manifest.json").read_text())
        self.assertEqual(manifest(), locked)
        identifiers = [row["case_id"] for row in locked["cases"]]
        self.assertEqual(len(identifiers), len(set(identifiers)))

    def test_frozen_cases_roundtrip_or_are_explicitly_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for case in cases():
                with self.subTest(case=case.case_id):
                    result = check_case(case, Path(temporary))
                    self.assertTrue(result["pass"], result)

    def test_fixed_seed_combination_cases(self) -> None:
        self.assertEqual(randomized_checks(1000), 1000)

    def test_prefix_sampling_preserves_exact_selected_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            raw = b">chr1 description\r\nACGT\r\nNNac\r\n"
            path.write_bytes(raw)
            sample = read_fasta_sample(path, 6)
            expected = b">chr1 description\r\nACGT\r\nNN"
            self.assertEqual(sample["input_scope"], "prefix")
            self.assertEqual(sample["original"], expected)
            self.assertEqual(sample["original_sha256"], hashlib.sha256(expected).hexdigest())
            self.assertEqual(reconstruct_full_fasta(sample["acgt"], sample), expected)

    def test_source_hash_does_not_depend_on_parsed_layout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            path.write_bytes(b">chr1\nACGT\n")
            with path.open("rb") as handle:
                lines = list(iter_fasta_lines(handle))
            lines[0] = replace(lines[0], ending=b"\r\n")
            with patch("genosarc.fasta_codec.iter_fasta_lines", return_value=iter(lines)):
                sample = read_fasta_sample(path, None)
            self.assertEqual(sample["original_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(sample["original"], path.read_bytes())
            self.assertNotEqual(reconstruct_full_fasta(sample["acgt"], sample), path.read_bytes())

    def test_legacy_binary_encoders_keep_explicit_lf_only_input(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            path.write_bytes(b">chr1\nACGT\n")
            sample = read_legacy_fasta_sample(path, None)
            self.assertNotIn("event_endings", sample["side_streams"])
            self.assertEqual(reconstruct_full_fasta(sample["acgt"], sample), path.read_bytes())
            for raw in (b">chr1\r\nACGT\r\n", b">chr1\nACGT"):
                path.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, "legacy encoders require"):
                    read_legacy_fasta_sample(path, None)

    def test_layout_stream_and_position_errors_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            path.write_bytes(b">chr1\nANRy\n")
            valid = read_fasta_sample(path, None)
        variants = [
            {"event_endings": b"\x00\x01"}, {"event_endings": b"\x01\x03"},
            {"event_endings": b"\x01"}, {"event_lengths_values": [5]},
            {"event_lengths_values": [5, 3]}, {"event_types": b"HX"},
            {"headers": b">bad"}, {"n_positions": [4]}, {"n_positions": [1, 1]},
            {"other_positions": [1, 3]}, {"other_chars": b"R"}, {"lowercase_positions": [-1]},
        ]
        for changes in variants:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_fasta_side_sample({**valid, **changes})
        with self.assertRaisesRegex(ValueError, "ACGT stream"):
            reconstruct_full_fasta(b"AA", valid)
        with self.assertRaisesRegex(ValueError, "event_endings"):
            raw_side_sample({key: value for key, value in valid["side_streams"].items() if key != "event_endings"}, 4, version=2)

    def test_literal_legacy_sentinel_bytes_do_not_consume_acgt(self) -> None:
        sample = {
            "total_sequence_chars": 4, "headers": b">chr1", "header_lengths_values": [5],
            "event_types": b"HS", "event_lengths_values": [5, 4], "n_positions": [],
            "other_positions": [1, 2], "other_chars": b"?\x00", "lowercase_positions": [],
        }
        self.assertEqual(reconstruct_full_fasta(b"AT", sample), b">chr1\nA?\x00T\n")
        unit = {"chunk_sequence_start0": 0, "chunk_sequence_end0": 4}
        self.assertEqual(reconstruct_unit(b"AT", sample, unit), b"A?\x00T")

    def test_index_and_parser_reject_sequence_whitespace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            path.write_bytes(b">chr1\n AC GT \n")
            for function in (lambda: read_fasta_sample(path, None), lambda: scan_fasta(path), lambda: scan_boundary_positions(path, [0])):
                with self.assertRaisesRegex(ValueError, "unsupported sequence byte"):
                    function()

    def test_cluster_final_line_without_newline_has_correct_fai_offsets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            for newline in (b"\n", b"\r\n"):
                path.write_bytes(b">chr1 desc" + newline + b"ACGT" + newline + b"NNac")
                rows = scan_fasta(path)
                with path.open("rb") as handle:
                    self.assertEqual(_copy_region(handle, rows[0], 2, 8), b"GTNNac")

    def test_cluster_restrictions_fail_explicitly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.fa"
            for raw in (
                b">chr1\nAC\nGTTTTT\nACG\n", b">chr1\nAC\n\nGT\n",
                b">chr1\nAC\nGTTTTT\n",
                b">empty\n>chr1\nACGT\n", b">chr1\nAC\r\nGT\n", b">\nACGT\n",
            ):
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    path.write_bytes(raw)
                    scan_fasta(path)

    def test_legacy_prototype_json_version_is_not_the_container_version(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "legacy.gfarcb"
            metadata = {"format": "genos-fasta-block-anchor-prototype", "version": 2, "blobs": []}
            header = json.dumps(metadata).encode()
            path.write_bytes(MAGIC + struct.pack("<Q", len(header)) + header)
            self.assertEqual(read_archive(path), (metadata, {}))
            metadata["format"] = "genosarc-gfarcb"
            header = json.dumps(metadata).encode()
            path.write_bytes(MAGIC + struct.pack("<Q", len(header)) + header)
            with self.assertRaisesRegex(ValueError, "version disagree"):
                read_archive(path)

    def test_side_only_cli_writes_v2_and_restores_bytes_without_gpu(self) -> None:
        for raw in (b">n-only description\r\nNNnn\nNn", b">empty1\r\n>empty2"):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source, archive, restored = root / "input.fa", root / "sample.gfarcb", root / "restored.fa"
                source.write_bytes(raw)
                argv = ["compress", "--input", str(source), "--output", str(archive),
                        "--model", str(root / "unused-model"), "--workers", "1", "--gpu-ids", "0"]
                with patch.object(sys, "argv", argv), patch("genosarc.multigpu_codec.load_codec_model", side_effect=AssertionError("GPU model must not load")), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(compress_main(), 0)
                self.assertTrue(archive.read_bytes().startswith(MAGIC_V2))
                metadata, stored = read_archive(archive)
                self.assertEqual(metadata["version"], 2)
                self.assertEqual(metadata["sample"]["original_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
                self.assertEqual(metadata["sample"]["original_bytes"], len(raw))
                self.assertEqual(verify_structure(archive)["schema"], "genosarc-gfarcb/v2")
                argv = ["decompress", "--archive", str(archive), "--output", str(restored),
                        "--model", str(root / "unused-model"), "--gpu-ids", "0"]
                with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(decompress_main(), 0)
                self.assertEqual(source.read_bytes(), restored.read_bytes())
                self.assertEqual(metadata["sample"]["original_sha256"], hashlib.sha256(restored.read_bytes()).hexdigest())
                raw_blobs = load_raw_blobs(metadata, stored)
                bad = copy.deepcopy(metadata)
                bad["sample"]["original_bytes"] += 1
                bad_archive = root / "bad.gfarcb"
                write_archive(bad_archive, bad, stored)
                with self.assertRaisesRegex(ValueError, "original_bytes"):
                    verify_structure(bad_archive)
                legacy = copy.deepcopy(metadata)
                legacy["version"] = 1
                legacy["physical_format"] = "GFARC_BLOCK_V1-json-header"
                legacy["sample"] = {key: value for key, value in metadata["sample"].items()
                                    if key not in ("original_bytes", "input_contract", "input_scope")}
                legacy["blobs"] = [row for row in metadata["blobs"] if row["name"] != "event_endings"]
                legacy_stored = {key: value for key, value in stored.items() if key != "event_endings"}
                legacy_raw = {key: value for key, value in raw_blobs.items() if key != "event_endings"}
                side = raw_side_sample(legacy_raw, metadata["sample"]["total_sequence_chars"])
                legacy_bytes = reconstruct_full_fasta(b"", side)
                legacy["sample"]["original_sha256"] = hashlib.sha256(legacy_bytes).hexdigest()
                legacy_path = root / "legacy.gfarcb"
                write_archive(legacy_path, legacy, legacy_stored)
                self.assertTrue(legacy_path.read_bytes().startswith(MAGIC))
                self.assertEqual(verify_structure(legacy_path)["schema"], "genosarc-gfarcb/v1")
                argv = ["decompress", "--archive", str(legacy_path), "--output", str(restored),
                        "--model", str(root / "unused-model"), "--gpu-ids", "0"]
                with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(decompress_main(), 0)
                self.assertEqual(restored.read_bytes(), legacy_bytes)

    def test_invalid_input_is_rejected_before_any_worker_runs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "bad.fa"
            archive = root / "bad.gfarcb"
            source.write_bytes(b">chr1\nAC?GT\n")
            argv = ["compress", "--input", str(source), "--output", str(archive),
                    "--model", str(root / "unused-model"), "--workers", "1", "--gpu-ids", "0"]
            with patch.object(sys, "argv", argv), patch("genosarc.multigpu_codec.encode_worker", side_effect=AssertionError("worker must not run")), self.assertRaisesRegex(ValueError, "unsupported sequence byte"):
                compress_main()
            self.assertFalse(archive.exists())


if __name__ == "__main__":
    unittest.main()
