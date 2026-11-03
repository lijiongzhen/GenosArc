import contextlib
import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from genosarc.cli import main as cli_main
from genosarc.cluster_tools import prepare_main, slice_main, summarize_main
from genosarc.codec_commands import MODEL_ASSET_SET_SHA256, MODEL_REVISION
from genosarc.source_layout import (
    assemble_fasta, file_sha256, read_source_region,
    save_source_layout, verify_whole_file_assembly,
)


def independent_sequences(raw):
    records = []
    for line in raw.splitlines():
        if line.startswith(b">"):
            records.append(bytearray())
        elif line:
            records[-1].extend(line)
    return [bytes(value) for value in records]


def simulate_restored_chunks(root, layout, sequences):
    for chunk in reversed(layout["chunks"]):
        data = sequences[chunk["record_index"]][chunk["start0"]:chunk["end0"]]
        path = root / chunk["decoded_fasta"]
        path.parent.mkdir(parents=True, exist_ok=True)
        # Deliberately discard source titles, line lengths and terminators.
        path.write_bytes(b">simulated_decoded_fragment\n" + b"\n".join(
            data[offset:offset + 3] for offset in range(0, len(data), 3)
        ) + b"\n")


class SourceLayoutTest(unittest.TestCase):
    RAW = (
        b"\r\n>empty_first long title  \r\n"
        b">chr10\tdescription  \nAcg\r\n\nTNRY\nws\r\n"
        b">empty_middle\n\r\n>chr2 second\r\nNN\nacgtn\r\n"
        b">empty_last"
    )

    def prepare(self, root, raw=None):
        raw = self.RAW if raw is None else raw
        source = root / "input.fa"
        source.write_bytes(raw)
        layout = save_source_layout(source, root / "bundle", chunk_size=4, checkpoint_stride=2)
        simulate_restored_chunks(root / "bundle", layout, independent_sequences(raw))
        return source, root / "bundle" / "source_layout.json", layout

    def test_portable_layout_restores_source_without_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, layout_path, layout = self.prepare(root)
            source.unlink()
            (layout_path.parent / "source_sequence_index.json").unlink()
            layout["chunks"].reverse()
            layout_path.write_text(json.dumps(layout))
            output = root / "restored.fa"
            report = assemble_fasta(layout_path, layout_path.parent, output)
            self.assertEqual(output.read_bytes(), self.RAW)
            self.assertEqual(report["restored_sha256"], hashlib.sha256(self.RAW).hexdigest())
            self.assertEqual(report["records"], 5)
            self.assertFalse(report["source_input_used_for_reconstruction"])
            self.assertIsNone(report["reference_bytes_equal"])
            events = gzip.decompress((layout_path.parent / layout["events"]["path"]).read_bytes())
            self.assertNotIn(b"Acg", events)
            self.assertNotIn(b"sequence_sha256", events)

    def test_final_newline_states_and_empty_records(self):
        cases = [
            b">a\n>b", b">a\r\n>b\r\n", b">a\n\n>b\r\n\n",
            b">a\nAC\n>b\r\n", b">a\r\nAC\n>b\r\nT",
            b">a\r\nAC\r\n>b\nT\n\r\n",
            ">a 中文说明 café\t \r\nAcNRY\n>b 空记录".encode(),
        ]
        for raw in cases:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, layout_path, _ = self.prepare(root, raw)
                output = root / "restored.fa"
                report = assemble_fasta(layout_path, layout_path.parent, output, reference=source)
                self.assertEqual(output.read_bytes(), raw)
                self.assertTrue(report["reference_bytes_equal"])

    def test_sparse_seek_within_long_lines_and_across_mixed_endings(self):
        raw = b">a\r\nACGTNRYacgt\n\nWSKM\r\nBDHV\n>b\nNN"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, layout_path, _ = self.prepare(root, raw)
            index = json.loads((layout_path.parent / "source_sequence_index.json").read_text())
            expected = independent_sequences(raw)[0]
            for start in range(len(expected)):
                for end in range(start + 1, len(expected) + 1):
                    self.assertEqual(read_source_region(source, index, "a", start, end), expected[start:end])
            self.assertEqual(read_source_region(source, index, "b", 0, 2), b"NN")

    def test_missing_bad_truncated_extra_swapped_fragments_are_rejected(self):
        for corruption in ("missing", "wrong_base", "truncated", "extra", "multi_record", "swapped"):
            with self.subTest(corruption=corruption), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _, layout_path, layout = self.prepare(root)
                first = layout_path.parent / layout["chunks"][0]["decoded_fasta"]
                if corruption == "missing":
                    first.unlink()
                elif corruption == "wrong_base":
                    first.write_bytes(b">wrong\nTTTT\n")
                elif corruption == "truncated":
                    first.write_bytes(b">short\nAcg\n")
                elif corruption == "extra":
                    first.write_bytes(b">long\nAcgTN\n")
                elif corruption == "multi_record":
                    first.write_bytes(b">one\nAc\n>two\ngT\n")
                else:
                    second = layout_path.parent / layout["chunks"][1]["decoded_fasta"]
                    first_data, second_data = first.read_bytes(), second.read_bytes()
                    first.write_bytes(second_data)
                    second.write_bytes(first_data)
                output = root / "restored.fa"
                with self.assertRaises((ValueError, OSError)):
                    assemble_fasta(layout_path, layout_path.parent, output)
                self.assertFalse(output.exists())
                self.assertFalse(json.loads((root / "restored.fa.assembly.json").read_text())["complete"])
                self.assertFalse(list(root.glob(".restored.fa.*.tmp")))

    def test_invalid_coverage_identity_and_paths_are_rejected(self):
        for corruption in ("gap", "overlap", "duplicate_id", "duplicate_path", "escape", "record_order", "source_hash"):
            with self.subTest(corruption=corruption), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _, layout_path, layout = self.prepare(root)
                chunk = layout["chunks"][0]
                if corruption == "gap":
                    chunk["start0"] += 1
                elif corruption == "overlap":
                    layout["chunks"][1]["start0"] -= 1
                elif corruption == "duplicate_id":
                    layout["chunks"][1]["chunk_id"] = chunk["chunk_id"]
                elif corruption == "duplicate_path":
                    layout["chunks"][1]["decoded_fasta"] = chunk["decoded_fasta"]
                elif corruption == "escape":
                    chunk["decoded_fasta"] = "../input.fa"
                elif corruption == "record_order":
                    layout["records"].reverse()
                else:
                    layout["source_sha256"] = "0" * 64
                layout_path.write_text(json.dumps(layout))
                output = root / "restored.fa"
                with self.assertRaises(ValueError):
                    assemble_fasta(layout_path, layout_path.parent, output)
                self.assertFalse(output.exists())

    def test_corrupted_layout_blob_and_raw_event_hash_are_rejected(self):
        for corruption in ("stored", "raw", "post_eof", "truncated_gzip"):
            with self.subTest(corruption=corruption), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _, layout_path, layout = self.prepare(root)
                blob = layout_path.parent / layout["events"]["path"]
                if corruption == "stored":
                    data = bytearray(blob.read_bytes())
                    data[len(data) // 2] ^= 1
                    blob.write_bytes(data)
                elif corruption == "raw":
                    layout["events"]["raw_sha256"] = "0" * 64
                elif corruption == "truncated_gzip":
                    blob.write_bytes(blob.read_bytes()[:-5])
                    layout["events"]["stored_bytes"] = blob.stat().st_size
                    layout["events"]["stored_sha256"] = file_sha256(blob)
                else:
                    raw = gzip.decompress(blob.read_bytes())
                    raw += b'{"kind":"sequence","length":0,"repeat":1,"ending":1}\n'
                    blob.write_bytes(gzip.compress(raw, mtime=0))
                    layout["events"].update({"stored_bytes": blob.stat().st_size,
                        "stored_sha256": file_sha256(blob), "raw_bytes": len(raw),
                        "raw_sha256": hashlib.sha256(raw).hexdigest()})
                layout_path.write_text(json.dumps(layout))
                output = root / "restored.fa"
                with self.assertRaises((ValueError, OSError, EOFError)):
                    assemble_fasta(layout_path, layout_path.parent, output)
                self.assertFalse(output.exists())

    def test_reference_is_only_used_for_final_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, layout_path, _ = self.prepare(root)
            source.write_bytes(b">different\nTTTT\n")
            with self.assertRaisesRegex(ValueError, "external reference"):
                assemble_fasta(layout_path, layout_path.parent, root / "restored.fa", reference=source)
            self.assertFalse((root / "restored.fa").exists())

    def test_existing_outputs_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, layout_path, _ = self.prepare(root)
            output = root / "restored.fa"
            output.write_bytes(b"keep me")
            with self.assertRaises(FileExistsError):
                assemble_fasta(layout_path, layout_path.parent, output)
            self.assertEqual(output.read_bytes(), b"keep me")
            with self.assertRaises(FileExistsError):
                save_source_layout(source, layout_path.parent)
            with self.assertRaisesRegex(ValueError, "different paths"):
                assemble_fasta(layout_path, layout_path.parent, root / "same", root / "same")

    def test_wrong_source_hash_never_publishes_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.fa"
            source.write_bytes(self.RAW)
            with self.assertRaisesRegex(ValueError, "source SHA256 mismatch"):
                save_source_layout(source, root / "bundle", expected_source_sha256="0" * 64)
            self.assertEqual(list((root / "bundle").iterdir()), [])

    def test_prepare_and_slice_cli_support_general_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.fa"
            source.write_bytes(self.RAW)
            bundle = root / "bundle"
            with patch.object(sys, "argv", ["prepare-cluster", "--fasta", str(source),
                "--out-root", str(bundle), "--ranks", "3", "--chunk-size", "4"]), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(prepare_main(), 0)
            plan = json.loads((bundle / "chunk_manifest.json").read_text())
            self.assertEqual(plan["contigs"], ["empty_first", "chr10", "empty_middle", "chr2", "empty_last"])
            self.assertEqual(sum(plan["worker_estimated_bases"]), 16)
            for row in reversed(plan["rows"]):
                path = bundle / row["chunk_fasta"]
                with patch.object(sys, "argv", ["slice-fasta", "--plan", str(bundle / "chunk_manifest.json"),
                    "--chunk-id", str(row["chunk_id"]), "--output", str(path)]), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(slice_main(), 0)
                data = independent_sequences(path.read_bytes())[0]
                expected = independent_sequences(self.RAW)[row["record_index"]][row["start0"]:row["end0"]]
                self.assertEqual(data, expected)
            source.write_bytes(source.read_bytes().replace(b"Acg", b"Tcg"))
            with patch.object(sys, "argv", ["slice-fasta", "--plan", str(bundle / "chunk_manifest.json"),
                "--chunk-id", "0", "--output", str(root / "bad.fa")]):
                with self.assertRaisesRegex(ValueError, "differs from the frozen plan"):
                    slice_main()
            self.assertFalse((root / "bad.fa").exists())

    def test_whole_file_gate_checks_disk_not_only_saved_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, layout_path, layout = self.prepare(root)
            bundle = layout_path.parent
            plan = {"source_layout": "source_layout.json", "source_layout_sha256": file_sha256(layout_path),
                "source_bytes": len(self.RAW), "source_sha256": hashlib.sha256(self.RAW).hexdigest(),
                "rows": layout["chunks"]}
            with self.assertRaises(FileNotFoundError):
                verify_whole_file_assembly(bundle, plan)
            output = bundle / "whole_genome_restored.fa"
            report = bundle / "whole_file_assembly.json"
            assemble_fasta(layout_path, bundle, output, report, reference=source)
            self.assertGreater(verify_whole_file_assembly(bundle, plan)["source_layout_bytes"], 0)
            output.write_bytes(b"x" * len(self.RAW))
            with self.assertRaisesRegex(ValueError, "on disk fails"):
                verify_whole_file_assembly(bundle, plan)

    def test_cli_commands_are_cpu_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.fa"
            source.write_bytes(b">a\r\n>b")
            for command in (
                ["save-source-layout", "--input", str(source), "--out-dir", str(root / "bundle")],
                ["assemble-fasta", "--layout", str(root / "bundle/source_layout.json"),
                 "--chunks-root", str(root / "bundle"), "--output", str(root / "restored.fa")],
            ):
                with patch.object(sys, "argv", ["genosarc", *command]), contextlib.redirect_stdout(io.StringIO()), patch.dict(sys.modules, {"torch": None}):
                    self.assertEqual(cli_main(), 0)
            self.assertEqual(source.read_bytes(), (root / "restored.fa").read_bytes())

    def test_summary_cannot_accept_only_generated_chunk_roundtrips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "worker_status").mkdir()
            (root / "worker_status/rank000.status").write_text("status=0\n")
            case = root / "cases/chunk00000"
            case.mkdir(parents=True)
            (case / "case_status.txt").write_text("status=0\nroundtrip_ok=true\n")
            archive = case / "sample.gfarcb"
            archive.write_bytes(b"not-an-archive-test-placeholder")
            archive.with_suffix(".gfarcb.multigpu_encode_summary.json").write_text(json.dumps({
                "sample": {"total_sequence_chars": 4}, "encode_stats": {"elapsed_sec": 1}}))
            archive.with_suffix(".gfarcb.multigpu_decode_summary.json").write_text(json.dumps({
                "decode_stats": {"elapsed_sec": 1}}))
            plan = {"rows": [{"chunk_id": 0, "case_dir": "cases/chunk00000"}],
                "total_sequence_bases": 4, "source_bytes": 8, "source_sha256": "0" * 64,
                "model_revision": MODEL_REVISION, "model_asset_set_sha256": MODEL_ASSET_SET_SHA256,
                "schema_lock": {}}
            (root / "chunk_manifest.json").write_text(json.dumps(plan))
            (root / "whole_genome_coordinate_index.json").write_text(json.dumps({
                "coverage_complete": True, "chunks": 1, "covered_reference_bases": 4}))
            (root / "whole_genome_coordinate_index.json.gz").write_bytes(gzip.compress(b"{}"))
            (root / "source_fasta_final_status.txt").write_text("status=PASS\n")
            for name in ("model_provenance.json", "model_provenance_final.json"):
                (root / name).write_text(json.dumps({"match": True, "aggregate_sha256": MODEL_ASSET_SET_SHA256}))
            with patch.object(sys, "argv", ["summarize-cluster", "--out-root", str(root), "--expected-ranks", "1"]), patch(
                "genosarc.cluster_tools.validate_global_index"
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(summarize_main(), 1)
            summary = json.loads((root / "completion_status.json").read_text())
            self.assertFalse(summary["complete"])
            self.assertFalse(summary["whole_source_file_roundtrip_ok"])
            self.assertTrue(summary["source_final_sha256_ok"])
            source = root / "input.fa"
            source.write_bytes(b">c\nACGT\n")
            layout = save_source_layout(source, root, chunk_size=4)
            simulate_restored_chunks(root, layout, [b"ACGT"])
            plan.update({
                "source_layout": "source_layout.json",
                "source_layout_sha256": file_sha256(root / "source_layout.json"),
                "source_sha256": layout["source_sha256"],
            })
            (root / "chunk_manifest.json").write_text(json.dumps(plan))
            assembled = root / "whole_genome_restored.fa"
            assemble_fasta(root / "source_layout.json", root, assembled,
                           root / "whole_file_assembly.json", source)
            with patch.object(sys, "argv", ["summarize-cluster", "--out-root", str(root), "--expected-ranks", "1"]), patch(
                "genosarc.cluster_tools.validate_global_index"
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(summarize_main(), 0)
            summary = json.loads((root / "completion_status.json").read_text())
            self.assertTrue(summary["whole_source_file_roundtrip_ok"])
            self.assertEqual(summary["total_bundle_bytes"], archive.stat().st_size
                + summary["source_layout_bytes"] + summary["coordinate_index_gzip_bytes"])
            assembled.write_bytes(b">c\nTTTT\n")
            with patch.object(sys, "argv", ["summarize-cluster", "--out-root", str(root), "--expected-ranks", "1"]), patch(
                "genosarc.cluster_tools.validate_global_index"
            ), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(summarize_main(), 1)
            self.assertTrue(json.loads((root / "whole_file_assembly.json").read_text())["complete"])
            self.assertFalse(json.loads((root / "completion_status.json").read_text())["complete"])


if __name__ == "__main__":
    unittest.main()
