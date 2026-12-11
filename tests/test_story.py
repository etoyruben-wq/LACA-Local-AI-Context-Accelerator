import json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from laca.story import analyse,command
from laca.workspace import ProjectWorkspace,WorkspaceError


class StoryTest(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        root=Path(t.name);self.w=ProjectWorkspace(root);self.w.initialize()
        self.p=root/"episode.json";self.plan=json.loads((Path(__file__).resolve().parents[1]/"examples/story/episode.json").read_text())
        self.save();(root/"media").mkdir()
        for name in ["marta.png","platform.png","voice-01.wav","wide.mp4","close.mp4"]:(root/"media"/name).write_bytes(b"fixture")
    def save(self):self.p.write_text(json.dumps(self.plan))
    def get(self,k):return analyse(self.w,"episode.json",k)["shots"][0]
    def approve(self,k,d):
        return command(self.w,SimpleNamespace(manifest="episode.json",shot=k,story_action="review",digest=d,actor="editor",result="APPROVED",reason="face, action and timing reviewed"))
    def test_reference_change_invalidates_only_affected_shot(self):
        for k in ("wide","close"):self.approve(k,self.get(k)["digest"])
        (self.w.root/"media/marta.png").write_bytes(b"changed")
        self.assertEqual(self.get("wide")["status"],"APPROVED")
        self.assertEqual(self.get("close")["status"],"STALE")
    def test_review_races_with_rewritten_narration(self):
        d=self.get("wide")["digest"];self.plan["beats"][0]["text"]="Later";self.save()
        with self.assertRaises(WorkspaceError):self.approve("wide",d)
    def test_gap_and_missing_clip_block_approval(self):
        self.plan["shots"][1]["start_ms"]=2600;self.save()
        self.assertIn("shot_gap:close",analyse(self.w,"episode.json")["timeline_issues"])
        with self.assertRaises(WorkspaceError):self.approve("close",self.get("close")["digest"])
        (self.w.root/"media/close.mp4").unlink()
        self.assertEqual(self.get("close")["status"],"BLOCKED")
