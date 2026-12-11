import json
import tempfile
import unittest
from pathlib import Path

from laca.workspace import ProjectWorkspace, WorkspaceError
from laca.focus import Focus


class FocusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.ws = {}
        for name in ("alpha","beta"):
            root = self.base / name
            root.mkdir()
            w = ProjectWorkspace(root)
            w.initialize()
            self.ws[name] = w

    def test_restart_switch_and_source_change(self):
        a,b = self.ws.values()
        f = Focus(a)
        src = a.root / 'build.txt'
        src.write_text('one')
        f.note("build","Only A passed",source="build.txt",task="ship",step="check")
        f.note("project","Project note")
        f.select("ship","check",session="one")
        self.assertIn("SOURCE_UNCHANGED",a.build_context("one")["text"])
        self.assertNotIn("Only A passed",b.build_context("one")["text"])
        src.write_text('two')
        reopened = ProjectWorkspace(a.root)
        self.assertIn("STALE",reopened.build_context("one")["text"])
        f.select("ship","prepare",session="one")
        text = reopened.build_context("one")["text"]
        self.assertNotIn("Only A passed",text)
        self.assertIn("Project note",text)

    def test_shared_skill_loads_only_by_reference(self):
        a,b = self.ws.values()
        doc = self.base / "hash.json"
        doc.write_text(json.dumps(dict(skill_id="hash",version="1",instructions="Compare both digests")))
        for ws in (a,b):
            Focus(ws).link(doc)
            Focus(ws).bind("hash","1","ship","verify")
        f=Focus(a)
        f.select("ship","build",session="one")
        self.assertNotIn("Skill hash",a.build_context("one")["text"])
        f.select("ship","verify",session="one")
        text=a.build_context("one")["text"]
        self.assertIn("Skill hash",text)
        self.assertNotIn("Compare both",text)
        self.assertEqual(f.show("hash","1")["instructions"],"Compare both digests")
        doc.write_text("{}")
        with self.assertRaises(WorkspaceError):
            f.show("hash","1")

    def test_old_task_profiles_and_disagreement(self):
        a=self.ws["alpha"]; f=Focus(a)
        a.add_skill_profile("build",version="1",scope="task",task_id="release",provenance="operator")
        f.select("draft",session="test")
        self.assertNotIn("Skill build",a.build_context("test")["text"])
        for key,body in [("a","Approved"),("b","Pending")]:
            f.note(key,body,topic="release",origin=key)
        f.select("release",session="test")
        text=a.build_context("test")["text"]
        self.assertIn("Skill build",text)
        self.assertEqual(text.count("REVIEW_DIFFERING_NOTES"),2)
        with self.assertRaises(WorkspaceError):
            f.note("a","overwrite")
        with self.assertRaises(WorkspaceError):
            f.select(None,"step")

    def test_two_chats_two_projects_restart_and_expiry(self):
        from unittest.mock import patch
        a,b=self.ws.values()
        f=Focus(a)
        f.select("build","verify",session="A",paths=["src"])
        f.select("docs","review",session="B",paths=["docs"])
        f.note("common","Shared warning")
        Focus(b).select("other",session="A")
        for session,task,absent in [("A","build","docs"),("B","docs","build")]:
            text=ProjectWorkspace(a.root).build_context(session)["text"]
            self.assertIn("Active task: "+task,text)
            self.assertNotIn("Active task: "+absent,text)
            self.assertIn("Shared warning",text)
        self.assertNotIn("Active task:",a.build_context("fresh")["text"])
        with patch("laca.focus.time.time",return_value=10**10):
            rows=f.who()["sessions"]
            self.assertEqual([r["activity"] for r in rows],["unknown","unknown"])
            self.assertEqual(rows[0]["declared_paths"],["src"])

    def test_note_identity_and_replacement(self):
        f=Focus(self.ws["alpha"])
        for build in ("A","B"):
            f.note(build,"result "+build,topic="test",board="demo",build=build,check_kind="sim")
        self.assertNotIn("REVIEW_DIFFERING",self.ws["alpha"].build_context("c")["text"])
        f.note("fix","revised result",topic="test",board="demo",build="A",check_kind="sim",supersedes="A")
        self.assertNotIn("result A",self.ws["alpha"].build_context("c")["text"])
        with self.assertRaises(WorkspaceError):
            f.note("bad","oops",topic="test",build="C",supersedes="B")

    def test_recommendation_does_not_hide_skill(self):
        a=self.ws["alpha"];f=Focus(a)
        a.add_skill_profile("hash",version="1",scope="project",provenance="test")
        f.bind("hash","1","x",mode="recommend")
        self.assertIn("Skill hash@1; recommended=False",a.build_context("other")["text"])
        f.select("x",session="named")
        self.assertIn("Skill hash@1; recommended=True",a.build_context("named")["text"])

    def test_dependency_changes_after_validate(self):
        w=self.ws["alpha"]; dep=w.root/"contract"; dep.write_text("v1")
        tx=w.propose_changes({"code":"candidate"},dependencies=["contract"])["transaction_id"]
        w.validate_transaction(tx)
        dep.write_text("v2")
        with self.assertRaisesRegex(WorkspaceError,"dependency_changed"):
            w.commit_transaction(tx)
        self.assertFalse((w.root/"code").exists())

    def test_recipe_respects_declared_spec_actions(self):
        w=self.ws["alpha"];f=Focus(w)
        w.add_skill_profile("flash",version="1",scope="project",provenance="test",metadata={"required_actions":["install"]})
        w.create_spec("release","Verify only","verify",[{"text":"test","allowed_actions":["test"],"denied_actions":["install"]}])
        w.accept_spec("release")
        with self.assertRaisesRegex(WorkspaceError,"outside_spec"):
            f.show("flash","1","release")
