import unittest

from laca.evidence_graph import (
    EvidenceNode,
    EvidenceRelation,
    TypedEvidenceGraph,
)


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.graph = TypedEvidenceGraph()
        self.graph.add_node(
            EvidenceNode("source", "SOURCE")
        )
        self.graph.add_node(
            EvidenceNode("claim", "CLAIM")
        )

    def test_candidate_has_no_authority(self):
        self.graph.add_relation(
            EvidenceRelation(
                "relation-a",
                "SUPPORTS",
                "source",
                "claim",
                status="candidate",
                confidence=0.9,
            )
        )
        self.assertEqual(
            self.graph.neighbors("source"),
            [],
        )

    def test_validate_relation(self):
        self.graph.add_relation(
            EvidenceRelation(
                "relation-a",
                "SUPPORTS",
                "source",
                "claim",
            )
        )
        self.graph.validate_relation("relation-a")
        self.assertEqual(
            self.graph.neighbors("source"),
            ["claim"],
        )

    def test_invalid_relation_type(self):
        with self.assertRaises(ValueError):
            self.graph.add_relation(
                EvidenceRelation(
                    "relation-a",
                    "UNKNOWN",
                    "source",
                    "claim",
                )
            )

    def test_missing_node(self):
        with self.assertRaises(ValueError):
            self.graph.add_relation(
                EvidenceRelation(
                    "relation-a",
                    "SUPPORTS",
                    "source",
                    "missing",
                )
            )
