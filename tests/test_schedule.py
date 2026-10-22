import unittest

from genosarc.contiguous import contiguous_wave_shards, contiguous_wave_spans


class ScheduleTest(unittest.TestCase):
    def test_full_wave_is_coordinate_contiguous(self) -> None:
        spans = contiguous_wave_spans(8 * 320, workers=8, per_gpu_batch=320)
        self.assertEqual(
            spans,
            [(0, worker, worker * 320, (worker + 1) * 320) for worker in range(8)],
        )

    def test_tail_is_balanced_and_contiguous(self) -> None:
        spans = contiguous_wave_spans(801, workers=8, per_gpu_batch=320)
        self.assertEqual(spans[0], (0, 0, 0, 101))
        self.assertEqual(spans[-1], (0, 7, 701, 801))
        self.assertTrue(all(left[3] == right[2] for left, right in zip(spans, spans[1:])))

    def test_anchor_free_prologue_stays_on_worker_zero(self) -> None:
        items = [{"index": 0, "anchor": b""}] + [
            {"index": index, "anchor": b"A"} for index in range(1, 10)
        ]
        groups = contiguous_wave_shards(items, workers=2, per_gpu_batch=4)
        self.assertEqual(groups[0][0]["index"], 0)
        self.assertEqual([item["index"] for item in groups[0][1:5]], [1, 2, 3, 4])
        self.assertEqual([item["index"] for item in groups[1][:4]], [5, 6, 7, 8])
