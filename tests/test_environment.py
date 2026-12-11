import json
import sys
import tempfile
import unittest
from pathlib import Path

from laca.environment import EnvironmentProfiler
from laca.knowledge_state import KnowledgeState


class EnvironmentProfilerTests(unittest.TestCase):
    def test_capture_records_host_allowlist_and_declared_project_constraints(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pyproject.toml").write_text(
                '[project]\nname="sample"\nrequires-python=">=3.10"\n', encoding="utf-8"
            )
            (root / "CMakeLists.txt").write_text(
                "set(CMAKE_CXX_STANDARD 20)\nset(CMAKE_SYSTEM_NAME Linux)\nset(CMAKE_SYSTEM_PROCESSOR aarch64)\n",
                encoding="utf-8",
            )
            profiler = EnvironmentProfiler(root)
            snapshot = profiler.capture()
            self.assertIn("os", snapshot["host"])
            self.assertIn("python", snapshot["host"])
            self.assertIn("python", snapshot["tools"])
            self.assertEqual(snapshot["project_constraints"]["python_requires"], ">=3.10")
            self.assertEqual(snapshot["project_constraints"]["cxx_standards_declared"], ["20"])
            self.assertEqual(snapshot["project_constraints"]["target_architecture_declared"], ["aarch64"])
            serialized = json.dumps(snapshot)
            self.assertFalse(snapshot["privacy"]["environment_variables_dumped"])
            self.assertNotIn("/opt/", serialized)
            self.assertFalse(snapshot["privacy"]["absolute_tool_paths_stored"])

    def test_run_records_hashes_exit_code_and_redacts_sensitive_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "result.txt"
            profiler = EnvironmentProfiler(root)
            action = profiler.run(
                [sys.executable, "-c", "from pathlib import Path; Path('result.txt').write_text('ok')",
                 "--api-key", "do-not-record"],
                tool="python", language="python", outputs=["result.txt"],
            )
            self.assertEqual(action["exit_code"], 0)
            self.assertEqual(action["outputs_after"][0]["sha256"], __import__("hashlib").sha256(b"ok").hexdigest())
            self.assertEqual(action["command"][-1], "<redacted>")
            self.assertNotIn("do-not-record", (root / "AI_STATE/environment/tool_actions.jsonl").read_text())
            self.assertTrue(output.exists())

    def test_resume_and_vpack_projection_reference_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "file.txt").write_text("content", encoding="utf-8")
            profiler = EnvironmentProfiler(root)
            snapshot = profiler.capture()
            profiler.run([sys.executable, "-c", "from pathlib import Path; Path('built.py').write_text('x=1')"],
                         tool="python", language="python", outputs=["built.py"])
            state = KnowledgeState(root)
            state.checkpoint()
            context = state.restore_context(budget_tokens=300)["text"]
            self.assertIn(snapshot["environment_id"], context)
            self.assertIn("tool action: python / python", context)
            from laca.vpack_bridge import build_vpack_projection
            projection = build_vpack_projection(root)
            self.assertEqual(projection["ENVIRONMENT_PROFILE"]["profile_id"], snapshot["environment_id"])


if __name__ == "__main__":
    unittest.main()
