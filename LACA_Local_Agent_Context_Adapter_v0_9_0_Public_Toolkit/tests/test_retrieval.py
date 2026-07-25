import tempfile
import unittest
from pathlib import Path

from laca.retrieval import (
    DeterministicTestEmbeddingBackend,
    EvidenceQuery,
    EvidenceRecord,
    LACAEvidenceIndex,
)


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "evidence.db"

    def tearDown(self):
        self.temp.cleanup()

    def test_exact_id(self):
        index = LACAEvidenceIndex.open(self.database)
        index.add_records([
            EvidenceRecord("record-a", "alpha beta", "source-a")
        ])
        response = index.search(EvidenceQuery("record-a"))
        self.assertEqual(response.status, "OK")
        self.assertEqual(response.results[0].record_id, "record-a")
        index.close()

    def test_exact_phrase(self):
        index = LACAEvidenceIndex.open(self.database)
        index.add_records([
            EvidenceRecord("record-a", "alpha beta gamma", "source-a")
        ])
        response = index.search(EvidenceQuery("beta gamma"))
        self.assertEqual(response.status, "OK")
        index.close()

    def test_tombstone(self):
        index = LACAEvidenceIndex.open(self.database)
        index.add_records([
            EvidenceRecord("record-a", "alpha beta", "source-a")
        ])
        self.assertTrue(index.store.tombstone("record-a"))
        response = index.search(EvidenceQuery("alpha"))
        self.assertEqual(response.status, "ABSTAIN")
        index.close()

    def test_vector_plumbing(self):
        backend = DeterministicTestEmbeddingBackend()
        index = LACAEvidenceIndex.open(self.database, backend)
        index.add_records([
            EvidenceRecord("record-a", "alpha beta", "source-a")
        ])
        response = index.search(EvidenceQuery("alpha"))
        self.assertEqual(response.status, "OK")
        self.assertFalse(
            backend.health_check()["semantic_quality_validated"]
        )
        index.close()


    def test_unrelated_contradiction_does_not_globalize(self):
        index = LACAEvidenceIndex.open(self.database)
        index.add_records([
            EvidenceRecord("record-a", "bounded parser check", "source-a"),
            EvidenceRecord("left", "The operation is allowed", "source-b"),
            EvidenceRecord("right", "The operation is not allowed", "source-c"),
        ])
        response = index.search(EvidenceQuery("bounded parser"))
        self.assertEqual(response.status, "OK")
        index.close()

    def test_status(self):
        index = LACAEvidenceIndex.open(self.database)
        self.assertEqual(index.status()["status"], "HEALTHY")
        index.close()
