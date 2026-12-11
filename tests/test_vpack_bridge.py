import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from laca.ghost_store import GhostStore
from laca.knowledge_state import KnowledgeState
from laca.vpack_bridge import build_vpack_projection


class VPackBridgeTests(unittest.TestCase):
    def test_projection_preserves_base_delta_provenance_and_ghost_handle(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
            state = KnowledgeState(root)
            state.checkpoint()
            GhostStore(root).put("cold-a", "src/a.py", "source")
            (root / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")

            projection = build_vpack_projection(root)
            self.assertEqual(projection["integration_status"], "PROJECTION_ONLY")
            self.assertEqual(projection["runtime_encoding"], "NOT_IMPLEMENTED")
            self.assertFalse(projection["canonical_commit"])
            self.assertEqual(len(projection["EVENT"]), 1)
            self.assertEqual(projection["EVENT"][0]["event_type"], "FILE_ADDED")
            self.assertEqual(projection["OBJECT"][0]["provenance"]["path"], "src/a.py")
            self.assertEqual(projection["GHOST_HANDLE"][0]["ghost_id"], "cold-a")
            expected = projection["INTEGRITY"]["projection_hash"]
            projection["INTEGRITY"]["projection_hash"] = None
            actual = hashlib.sha256(json.dumps(projection, ensure_ascii=False, sort_keys=True,
                                              separators=(",", ":")).encode("utf-8")).hexdigest()
            self.assertEqual(expected, actual)


if __name__ == "__main__":
    unittest.main()
