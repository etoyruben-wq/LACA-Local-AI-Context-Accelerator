import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import laca.coordination as coordination_module
from laca.knowledge_state import KnowledgeState
from laca.coordination import CoordinationStore
from laca.event_maps import EventMapStore
from datetime import datetime, timezone


class KnowledgeStateTests(unittest.TestCase):
    def test_delta_verify_and_anchors_track_real_project_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "модуль.py").write_text("value = 1\n", encoding="utf-8")
            state = KnowledgeState(root)
            state.checkpoint()
            anchor = state.latest()["files"]["модуль.py"]["anchor"]
            self.assertEqual(state.read_anchor(anchor)["status"], "PASS")

            (root / "модуль.py").write_text("value = 2\n", encoding="utf-8")
            (root / "new.txt").write_text("new\n", encoding="utf-8")
            (root / "gone.txt").write_text("gone\n", encoding="utf-8")
            first_delta = state.delta()
            self.assertEqual(first_delta["counts"], {"added": 2, "modified": 1, "deleted": 0})
            self.assertEqual(state.verify()["status"], "STALE")
            self.assertEqual(state.read_anchor(anchor)["status"], "STALE")
            state.checkpoint()
            (root / "gone.txt").unlink()

            delta = state.delta()
            self.assertEqual(delta["counts"], {"added": 0, "modified": 0, "deleted": 1})
            self.assertEqual(state.verify()["status"], "STALE")
            self.assertEqual(state.read_anchor(anchor)["status"], "PASS")

    def test_resume_context_respects_token_budget_and_excludes_laca_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
            (root / "AI_STATE").mkdir()
            (root / "AI_STATE" / "secret.txt").write_text("must not be indexed", encoding="utf-8")
            state = KnowledgeState(root)
            state.checkpoint()
            self.assertNotIn("AI_STATE/secret.txt", state.latest()["files"])
            (root / "src" / "main.py").write_text("x = 2\n", encoding="utf-8")
            with patch("laca.knowledge_state.scan_project", side_effect=AssertionError("resume must not full-scan")):
                report = state.restore_context("main.py", budget_tokens=100)
            self.assertLessEqual(report["estimated_tokens"], 100)
            self.assertIn("verification=not_live_verified", report["text"])
            self.assertIn("deep-scan", report["text"])

    def test_checkpoint_history_is_append_only_and_project_scoped(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.txt").write_text("a", encoding="utf-8")
            state = KnowledgeState(root)
            state.checkpoint()
            state.checkpoint()
            self.assertTrue((state.history_dir / "000001.json").exists())
            self.assertTrue((state.history_dir / "000002.json").exists())
            other = KnowledgeState(root, Path(temp) / "separate")
            self.assertEqual(other.verify()["status"], "NO_BASELINE")

    def test_checkpoint_event_map_tracks_changes_and_file_map_is_complete_and_paged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.txt").write_text("one", encoding="utf-8")
            (root / "b.txt").write_text("two", encoding="utf-8")
            state = KnowledgeState(root)
            first = state.checkpoint()
            self.assertEqual(first["event_count"], 1)  # baseline marker
            (root / "a.txt").write_text("changed", encoding="utf-8")
            (root / "b.txt").unlink()
            (root / "c.txt").write_text("new", encoding="utf-8")
            second = state.checkpoint()
            self.assertEqual(second["event_count"], 3)

            daily = state.event_map("day")
            self.assertEqual(daily["event_count"], 4)  # baseline plus three observed changes
            self.assertIn("same-size/same-mtime edits may be missed", daily["capture_semantics"])
            self.assertEqual(daily["counts_by_kind"], {
                "baseline.created": 1, "file.added": 1, "file.deleted": 1, "file.modified": 1,
            })
            self.assertTrue(all(e["sequence"] > 0 for e in daily["events"]))
            self.assertTrue(all(e["anchor"] for e in daily["events"] if e["path"]))
            resume = state.restore_context("files", budget_tokens=400)
            self.assertIn("Daily event map (", resume["text"])
            self.assertIn("- recent event file.modified: a.txt", resume["text"])

            first_page = state.file_map(limit=1)
            second_page = state.file_map(limit=1, offset=1)
            self.assertEqual(first_page["file_count"], 2)
            self.assertEqual(first_page["freshness"], "CHECKPOINT_BASELINE_NOT_LIVE_VERIFIED")
            self.assertEqual(first_page["next_offset"], 1)
            self.assertIsNone(second_page["next_offset"])
            self.assertEqual({x["path"] for x in first_page["files"] + second_page["files"]},
                             {"a.txt", "c.txt"})

    def test_fast_scan_events_are_visible_without_advancing_full_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("old", encoding="utf-8")
            state = KnowledgeState(root)
            state.checkpoint()
            before_generation = state.latest()["generation"]
            state.record_fast_scan(9, [{
                "kind": "file.modified", "path": "src/a.py",
                "before": "old-hash", "after": "new-hash", "size": 3,
            }])
            events = state.event_map("day")
            self.assertEqual(events["event_count"], 2)
            self.assertEqual(events["events"][-1]["source"], "fast_scan")
            self.assertEqual(state.latest()["generation"], before_generation)

    def test_full_hash_reconciliation_schedule_uses_checkpoint_age(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.txt").write_text("baseline", encoding="utf-8")
            state = KnowledgeState(root)
            self.assertTrue(state.deep_scan_due())
            state.checkpoint()
            self.assertFalse(state.deep_scan_due(max_age_seconds=10**9))
            self.assertTrue(state.deep_scan_due(max_age_seconds=0))

    def test_event_map_hierarchy_uses_daily_weekly_monthly_and_yearly_windows(self):
        with tempfile.TemporaryDirectory() as temp:
            store = EventMapStore(Path(temp) / "events.sqlite")
            project = "project:test"
            stamps = [
                datetime(2026, 10, 22, 12, tzinfo=timezone.utc),
                datetime(2026, 10, 21, 12, tzinfo=timezone.utc),
                datetime(2026, 9, 30, 12, tzinfo=timezone.utc),
                datetime(2025, 10, 22, 12, tzinfo=timezone.utc),
            ]
            for generation, stamp in enumerate(stamps, 1):
                store.append_checkpoint(project, generation, [{
                    "kind": "file.modified", "path": f"src/{generation}.py",
                    "before": "old", "after": f"new-{generation}", "size": 10,
                }], observed_at=stamp.timestamp())
            now = datetime(2026, 10, 22, 18, tzinfo=timezone.utc)
            self.assertEqual(store.get_map(project, "day", now=now)["event_count"], 1)
            week = store.get_map(project, "week", now=now)
            self.assertEqual(week["event_count"], 2)
            self.assertEqual(len(week["child_maps"]), 7)
            month = store.get_map(project, "month", now=now)
            self.assertEqual(month["event_count"], 2)
            self.assertTrue(all(child.startswith("day:") for child in month["child_maps"]))
            year = store.get_map(project, "year", now=now)
            self.assertEqual(year["event_count"], 3)
            self.assertEqual(len(year["child_maps"]), 12)

    def test_resume_includes_shared_tasks_and_approved_decisions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "README.md").write_text("project", encoding="utf-8")
            state = KnowledgeState(root)
            state.checkpoint()
            policy = root / "trusted-policy.json"
            lead_token = "lead-0123456789abcdef0123456789abcd"
            agent_token = "agent-a-0123456789abcdef0123456789"
            policy.write_text(json.dumps({"schema_version": 1, "agents": {
                "lead": {"authority": 2, "token_sha256": hashlib.sha256(lead_token.encode()).hexdigest()},
                "agent-a": {"authority": 1, "token_sha256": hashlib.sha256(agent_token.encode()).hexdigest()},
            }}), encoding="utf-8")
            ledger = CoordinationStore(root / "AI_STATE" / "coordination.sqlite", policy)
            admin_token = "operator-admin-0123456789abcdef0123456789abcd"
            admin_hash_path = root / "operator-token.sha256"
            admin_hash_path.write_text(hashlib.sha256(admin_token.encode()).hexdigest(), encoding="ascii")
            admin_hash_path.chmod(0o600)
            with patch.object(coordination_module, "ADMIN_HASH_PATH", admin_hash_path):
                ledger.initialize_policy(admin_token)
            ledger.register_agent("lead", lead_token)
            ledger.register_agent("agent-a", agent_token)
            ledger.create_task("T-7", "finish recovery", "lead", ["src"], "agent-a", agent_token)
            ledger.propose_decision("D-2", "memory", "manifest", "agent-a", credential=agent_token)
            ledger.approve_decision("D-2", "lead", lead_token)
            context = state.restore_context("recovery", budget_tokens=200)["text"]
            self.assertIn("T-7", context)
            self.assertIn("D-2", context)


if __name__ == "__main__":
    unittest.main()
