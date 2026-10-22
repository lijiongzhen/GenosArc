from pathlib import Path
import tempfile
import unittest

from genosarc.archive_codec import MAGIC, read_archive, write_archive
from genosarc.schema import validate_archive_metadata


def metadata() -> dict[str, object]:
    return {
        "format": "genosarc-gfarcb",
        "version": 1,
        "physical_format": "GFARC_BLOCK_V1-json-header",
        "model": {
            "repository": "BGI-HangzhouAI/Genos-1.2B",
            "revision": "7" * 40,
            "asset_set_sha256": "3" * 64,
        },
        "codec": {
            "profile": "speed-v1",
            "alphabet": "ACGT",
            "block_size": 4096,
            "anchor_len": 64,
            "cdf_bits": 12,
            "temperature": 1.0,
            "cdf_tie_eps": 0.0,
            "side_compression": "brotli_11",
            "encode_mode": "batched-step-multigpu",
            "per_gpu_batch": 320,
            "workers": 8,
            "scheduling": "contiguous-wave-v1",
            "wave_batch_size": 320,
        },
        "sample": {
            "max_sequence_chars": 4,
            "total_sequence_chars": 4,
            "acgt_bases": 4,
            "n_bases": 0,
            "other_bases": 0,
            "lowercase_bases": 0,
            "records": 1,
            "seq_lines": 1,
            "original_sha256": "a" * 64,
            "acgt_sha256": "b" * 64,
        },
        "block_count": 0,
        "blocks": [],
        "blobs": [],
        "encode_stats": {},
        "worker_stats": [],
    }


class ArchiveFormatTest(unittest.TestCase):
    def test_json_archive_header_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "empty.gfarcb"
            expected = metadata()
            validate_archive_metadata(expected)
            write_archive(archive, expected, {})
            self.assertTrue(archive.read_bytes().startswith(MAGIC))
            observed, blobs = read_archive(archive)
            self.assertEqual(observed, expected)
            self.assertEqual(blobs, {})
