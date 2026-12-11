import json
import tempfile
import unittest
from pathlib import Path

from laca.workspace import (
    AmbiguousProjectError,
    ProjectRegistry,
    ProjectWorkspace,
    StaleBaseError,
    WorkspaceError,
    benchmark_repeated_context,
    hash_file,
)


class WorkspaceTests(unittest.TestCase):
    def make_workspace(self, root: Path) -> ProjectWorkspace:
        root.mkdir(parents=True, exist_ok=True)
        workspace = ProjectWorkspace(root)
        workspace.initialize()
        return workspace

    def test_registry_routes_twenty_projects_without_state_mixing_and_reports_ambiguity(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            registry = ProjectRegistry(base / "registry")
            records = []
            for index in range(20):
                root = base / f"project-{index:02d}"
                root.mkdir()
                records.append(registry.register(root, name=f"Project {index:02d}", aliases=[f"p{index}"]))
            self.assertEqual(registry.list_projects()["count"], 20)
            registry.use("p7")
            self.assertEqual(registry.resolve()["project_id"], records[7]["project_id"])
            self.assertNotEqual(records[7]["passport"], records[8]["passport"])
            reopened_registry = ProjectRegistry(base / "registry")
            self.assertEqual(reopened_registry.resolve()["project_id"], records[7]["project_id"])
            reopened_workspace = ProjectWorkspace(base / "project-07")
            self.assertEqual(reopened_workspace.initialize()["project_id"], records[7]["project_id"])
            registry.register(base / "project-00", aliases=["shared"])
            registry.register(base / "project-01", aliases=["shared"])
            with self.assertRaises(AmbiguousProjectError):
                registry.resolve("shared")

    def test_spec_revisions_are_immutable_and_acceptance_does_not_rewrite_history(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = self.make_workspace(Path(temp))
            workspace.create_spec("core", "Core", "Build it", ["One", "Two"], actor="human")
            first = workspace.state_dir / "specs" / "core" / "rev-0001.json"
            first_hash = hash_file(first)
            workspace.revise_spec("core", requirements=[{"requirement_id": "REQ-001", "text": "One revised"}],
                                  actor="human", reason="clarified")
            workspace.accept_spec("core", actor="reviewer")
            self.assertEqual(hash_file(first), first_hash)
            self.assertTrue((first.parent / "rev-0002.json").exists())
            self.assertTrue((first.parent / "acceptance-rev-0002.json").exists())

    def test_feature_continuity_cards_and_manual_edit_conflict(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = self.make_workspace(root)
            workspace.set_feature("F-1", title="Resume", status="IMPLEMENTED", requirement_ids=["REQ-1"])
            self.assertIn("F-1", (root / "FEATURE_STATUS.md").read_text(encoding="utf-8"))
            self.assertEqual(workspace.render_cards()["status"], "PASS")
            (root / "NEXT.md").write_text("human plan\n", encoding="utf-8")
            conflict = workspace.render_cards()
            self.assertEqual(conflict["status"], "CONFLICT")
            self.assertEqual((root / "NEXT.md").read_text(encoding="utf-8"), "human plan\n")
            self.assertTrue((workspace.state_dir / "NEXT.md.generated").exists())

    def test_skill_profile_cannot_raise_authority_and_versions_are_immutable(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = self.make_workspace(Path(temp))
            workspace.add_skill_profile("build", version="1", scope="project", provenance="docs/build.md")
            with self.assertRaises(WorkspaceError):
                workspace.add_skill_profile("build", version="2", scope="project", provenance="x",
                                            metadata={"authority": "admin"})
            with self.assertRaises(WorkspaceError):
                workspace.add_skill_profile("build", version="1", scope="project", provenance="x")

    def test_external_changes_use_unknown_actor_and_only_confirm_unambiguous_rename(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = self.make_workspace(root)
            (root / "old.txt").write_bytes(b"same")
            workspace.observe_changes()
            (root / "old.txt").rename(root / "new.txt")
            report = workspace.observe_changes()
            self.assertEqual(report["count"], 1)
            self.assertEqual(report["changes"][0]["operation"], "rename")
            self.assertEqual(report["changes"][0]["actor"], "UNKNOWN")

    def test_verification_becomes_stale_when_dependency_hash_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = self.make_workspace(root)
            (root / "input.txt").write_bytes(b"v1")
            workspace.add_recipe("test", command=["python", "-m", "unittest"], inputs=["input.txt"])
            workspace.record_verification("test", exit_code=0, evidence=["report.json"])
            self.assertEqual(workspace.stale_verifications(), [])
            (root / "input.txt").write_bytes(b"v2")
            self.assertEqual(workspace.stale_verifications()[0]["recipe_id"], "test")

    def test_context_budget_pages_mandatory_content_and_tracks_delivery(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = self.make_workspace(Path(temp))
            workspace.create_spec("long", "Long", "prompt", ["x" * 300])
            workspace.accept_spec("long", actor="reviewer")
            workspace.add_issue("I-1", "critical issue " + "y" * 200, severity="critical")
            first = workspace.build_context("session-a", budget_tokens=40, page=0)
            self.assertEqual(first["status"], "PARTIAL_MANDATORY")
            self.assertTrue(first["mandatory_omitted_content_ids"])
            second = workspace.build_context("session-a", budget_tokens=40, page=1)
            self.assertEqual(first["project_id"], second["project_id"])
            sessions = json.loads(next((workspace.state_dir / "sessions").glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(len(sessions["sessions"]["session-a"]["deliveries"]), 2)

    def test_concurrent_proposals_reject_stale_base(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = self.make_workspace(root)
            (root / "value.txt").write_bytes(b"base")
            first = workspace.propose_changes({"value.txt": "first"}, authorized_scopes=["value.txt"])
            second = workspace.propose_changes({"value.txt": "second"}, authorized_scopes=["value.txt"])
            workspace.validate_transaction(first["transaction_id"])
            workspace.validate_transaction(second["transaction_id"])
            workspace.commit_transaction(first["transaction_id"])
            with self.assertRaises(StaleBaseError):
                workspace.commit_transaction(second["transaction_id"])
            self.assertEqual((root / "value.txt").read_text(encoding="utf-8"), "first")

    def test_partial_multi_file_commit_is_recovered_from_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = self.make_workspace(root)
            (root / "a.txt").write_bytes(b"a0")
            (root / "b.txt").write_bytes(b"b0")
            proposal = workspace.propose_changes({"a.txt": "a1", "b.txt": "b1"})
            tx = proposal["transaction_id"]
            workspace.validate_transaction(tx)
            with self.assertRaisesRegex(RuntimeError, "simulated_crash"):
                workspace.commit_transaction(tx, simulate_crash_after=1)
            self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "a1")
            self.assertEqual((root / "b.txt").read_text(encoding="utf-8"), "b0")
            recovered = workspace.recover_transaction(tx)
            self.assertTrue(recovered["recovered"])
            self.assertEqual((root / "b.txt").read_text(encoding="utf-8"), "b1")

    def test_scope_and_project_boundary_are_enforced(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            workspace = self.make_workspace(root)
            with self.assertRaises(WorkspaceError):
                workspace.propose_changes({"docs/x.md": "x"}, authorized_scopes=["src"])
            with self.assertRaises(WorkspaceError):
                workspace.propose_changes({"../escape.txt": "x"})

    def test_reference_benchmark_is_reproducible_and_reports_tokenizer_boundary(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = self.make_workspace(root)
            (root / "README.md").write_text(("Long project documentation. " * 200) + "\n", encoding="utf-8")
            workspace.create_spec("core", "Core", "prompt", ["Preserve correctness"])
            workspace.accept_spec("core", actor="reviewer")
            workspace.render_cards()
            report = benchmark_repeated_context(workspace, ["resume core", "verify core"])
            self.assertEqual(report["status"], "PASS")
            self.assertIn("not an OpenAI/model billing tokenizer", report["tokenizer_boundary"])
            self.assertEqual(len(report["runs"]), 2)


if __name__ == "__main__":
    unittest.main()
