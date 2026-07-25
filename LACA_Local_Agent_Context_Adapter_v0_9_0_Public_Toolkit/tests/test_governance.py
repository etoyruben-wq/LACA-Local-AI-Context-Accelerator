import unittest
from datetime import datetime, timedelta, timezone

from laca.retrieval import (
    EvidenceRecord,
    abstention,
    detect_contradiction,
    freshness,
)


class GovernanceTests(unittest.TestCase):
    def test_superseded_not_fresh(self):
        state, score = freshness(
            EvidenceRecord(
                "record-a",
                "content",
                "source-a",
                status="superseded",
            )
        )
        self.assertEqual(score, 0.0)
        self.assertEqual(state, "SUPERSEDED")

    def test_expired(self):
        past = (
            datetime.now(timezone.utc)
            - timedelta(days=1)
        ).isoformat()
        state, score = freshness(
            EvidenceRecord(
                "record-a",
                "content",
                "source-a",
                valid_until=past,
            )
        )
        self.assertEqual(state, "EXPIRED")
        self.assertEqual(score, 0.0)

    def test_negation_contradiction(self):
        left = EvidenceRecord(
            "left",
            "The operation is allowed",
            "source-a",
        )
        right = EvidenceRecord(
            "right",
            "The operation is not allowed",
            "source-b",
        )
        self.assertIsNotNone(
            detect_contradiction(left, right)
        )

    def test_numeric_contradiction(self):
        left = EvidenceRecord(
            "left",
            "The limit is 10 units",
            "source-a",
        )
        right = EvidenceRecord(
            "right",
            "The limit is 20 units",
            "source-b",
        )
        self.assertIsNotNone(
            detect_contradiction(left, right)
        )

    def test_abstain_no_results(self):
        self.assertEqual(
            abstention(0),
            (True, "NO_ELIGIBLE_RESULTS"),
        )

    def test_abstain_hard_contradiction(self):
        self.assertEqual(
            abstention(2, hard_contradictions=1),
            (True, "HARD_CONTRADICTION"),
        )
