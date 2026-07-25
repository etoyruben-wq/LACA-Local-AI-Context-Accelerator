import unittest

from laca.retrieval import (
    EvidenceResult,
    reciprocal_rank_fusion,
)


def result(
    result_id,
    record_id,
    content="same content",
    source_id="source-a",
):
    return EvidenceResult(
        result_id=result_id,
        record_id=record_id,
        source_id=source_id,
        content=content,
        final_score=1.0,
    )


class RRFTests(unittest.TestCase):
    def test_duplicate_across_channels(self):
        output = reciprocal_rank_fusion([
            [result("one", "record-a")],
            [result("two", "record-a")],
        ])
        self.assertEqual(len(output), 1)

    def test_ineligible_ignored(self):
        item = result("one", "record-a")
        item.eligible = False
        self.assertEqual(
            reciprocal_rank_fusion([[item]]),
            [],
        )

    def test_independent_records_retained(self):
        output = reciprocal_rank_fusion([[
            result("one", "record-a", "content a"),
            result("two", "record-b", "content b"),
        ]])
        self.assertEqual(len(output), 2)
