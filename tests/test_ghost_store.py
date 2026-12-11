import tempfile
import unittest
from pathlib import Path

from laca.ghost_store import GhostStore
from laca.knowledge_state import KnowledgeState


class GhostStoreTests(unittest.TestCase):
    def test_ghost_wake_restores_exact_saved_text_and_marks_changed_source_stale(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "decision.md"
            # Write exact bytes so Windows newline translation cannot alter the
            # storage contract under test.
            source.write_bytes(b"approved wording\n")
            KnowledgeState(root).checkpoint()
            store = GhostStore(root)
            self.assertEqual(store.put("decision-v1", "decision.md", "decision")["status"], "PASS")
            source.write_bytes(b"new wording\n")

            restored = store.wake("decision-v1")
            self.assertEqual(restored["status"], "PASS")
            self.assertEqual(restored["fidelity_class"], "EXACT")
            self.assertEqual(restored["freshness"], "STALE")
            self.assertEqual(restored["authority"], "REFERENCE_ONLY")
            self.assertEqual(restored["text"], "approved wording\n")
            self.assertEqual(store.verify("decision-v1")["status"], "PASS")

    def test_ghost_ids_are_immutable_and_listing_does_not_load_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "note.txt"
            source.write_text("first", encoding="utf-8")
            store = GhostStore(root)
            store.put("note-1", "note.txt")
            source.write_text("second", encoding="utf-8")
            with self.assertRaises(ValueError):
                store.put("note-1", "note.txt")
            self.assertNotIn("text", store.list_records()["records"][0])

    def test_wake_pages_large_payloads_without_splitting_utf8_and_checks_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "note.txt").write_text("я" * 20, encoding="utf-8")
            store = GhostStore(root)
            store.put("long-note", "note.txt")
            first = store.wake("long-note", max_bytes=11)
            self.assertEqual(first["status"], "PARTIAL")
            self.assertEqual(first["text"], "я" * 5)
            second = store.wake("long-note", max_bytes=11, offset=first["next_offset"])
            self.assertEqual(second["text"], "я" * 5)
            record_path = store.records_dir / "long-note.json"
            import json
            record = json.loads(record_path.read_text(encoding="utf-8"))
            record["provenance"] = "forged"
            record_path.write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(store.verify("long-note")["status"], "INTEGRITY_ERROR")


if __name__ == "__main__":
    unittest.main()
