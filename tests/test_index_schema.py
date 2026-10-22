from copy import deepcopy
import unittest

from genosarc.schema import validate_chunk_index, validate_global_index


UNIT = {
    "unit_id": 0,
    "kind": "anchored-wave",
    "wave_id": 0,
    "superwave_id": 0,
    "worker_id": 0,
    "worker_wave_index": 1,
    "first_block_id": 1,
    "block_count": 1,
    "acgt_start": 0,
    "acgt_end": 4096,
    "chunk_sequence_start0": 0,
    "chunk_sequence_end0": 4096,
    "reference_start0": 0,
    "reference_end0": 4096,
    "range_offset": 0,
    "range_bytes": 100,
    "anchor_offset": 0,
    "anchor_bytes": 16,
    "n_ordinal_start": 0,
    "n_ordinal_end": 0,
    "other_ordinal_start": 0,
    "other_ordinal_end": 0,
}


def chunk_index() -> dict[str, object]:
    return {
        "schema_id": "org.genosarc.chunk-coordinate-index",
        "schema_version": 1,
        "version": 1,
        "scheduling": "contiguous-wave-v1",
        "coordinate_system": "0-based half-open",
        "contig": "chr1",
        "chunk_start0": 0,
        "chunk_end0": 4096,
        "source_fasta_name": "chunk.fa",
        "source_fasta_sha256": "a" * 64,
        "archive": "sample.gfarcb",
        "archive_sha256": "b" * 64,
        "block_size": 4096,
        "anchor_len": 64,
        "per_gpu_batch": 320,
        "workers": 8,
        "covered_reference_bases": 4096,
        "coverage_complete": True,
        "units": [UNIT],
    }


class IndexSchemaTest(unittest.TestCase):
    def test_chunk_index_requires_relative_archive_reference(self) -> None:
        payload = chunk_index()
        validate_chunk_index(payload)
        invalid = deepcopy(payload)
        invalid["archive"] = "/mnt/private/sample.gfarcb"
        with self.assertRaisesRegex(ValueError, "schema validation failed"):
            validate_chunk_index(invalid)
        invalid["archive"] = "../outside/sample.gfarcb"
        with self.assertRaisesRegex(ValueError, "schema validation failed"):
            validate_chunk_index(invalid)

    def test_global_index_requires_relative_references(self) -> None:
        payload = {
        "schema_id": "org.genosarc.global-coordinate-index",
        "schema_version": 1,
        "version": 1,
        "scheduling": "contiguous-wave-v1",
        "coordinate_system": "0-based half-open",
        "manifest": "chunk_manifest.tsv",
        "chunks": 1,
        "total_reference_bases": 4096,
        "covered_reference_bases": 4096,
        "coverage_complete": True,
        "contigs": [
            {
                "name": "chr1",
                "reference_start0": 0,
                "reference_end0": 4096,
                "first_global_unit_id": 0,
                "unit_count": 1,
            }
        ],
        "archives": [
            {
                "chunk_id": 0,
                "contig": "chr1",
                "start0": 0,
                "end0": 4096,
                "archive": "chunk000/sample.gfarcb",
                "archive_sha256": "b" * 64,
            }
        ],
        "entries": [
            {"global_unit_id": 0, "chunk_id": 0, "contig": "chr1", **UNIT}
        ],
        }
        validate_global_index(payload)
        payload["archives"][0]["archive"] = "/tmp/sample.gfarcb"
        with self.assertRaisesRegex(ValueError, "schema validation failed"):
            validate_global_index(payload)
