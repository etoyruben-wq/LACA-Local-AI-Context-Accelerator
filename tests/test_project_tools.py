import tempfile
import unittest
from pathlib import Path

from laca.project_tools import (
    AdvancedCodeAnalyzer,
    ContextOptimizer,
    ProjectGuardV2,
    SmartTaskPrioritizer,
    StateMerger,
    build_manifest,
    collect_project_metrics,
    generate_changelog,
)


class ProjectToolsTests(unittest.TestCase):
    def test_agent_launch_commands_are_not_split_across_lines(self):
        root = Path(__file__).resolve().parents[1]
        candidates = [*root.glob("*.md"), *root.glob("AI/**/*.md"), *root.glob("AI/**/*.bat")]
        broken = [str(path.relative_to(root)) for path in candidates
                  if b"AI\nun.py" in path.read_bytes()]
        self.assertEqual(broken, [])

    def test_code_analyzer(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "module.py"
            path.write_text(
                "import os\n"
                "def example(value):\n"
                "    if value:\n"
                "        return 1\n"
                "    return 0\n",
                encoding="utf-8",
            )
            report = AdvancedCodeAnalyzer().analyze(temp_dir)
            self.assertEqual(report["python_files"], 1)
            self.assertEqual(len(report["functions"]), 1)

    def test_metrics(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, "module.py").write_text(
                "class Example:\n"
                "    pass\n",
                encoding="utf-8",
            )
            report = collect_project_metrics(temp_dir)
            self.assertEqual(report["class_count"], 1)

    def test_prioritizer(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, "module.py").write_text(
                "# TODO improve\n",
                encoding="utf-8",
            )
            items = SmartTaskPrioritizer().prioritize(temp_dir)
            self.assertEqual(len(items), 1)

    def test_context_optimizer(self):
        text = "Important evidence sentence. " * 200
        report = ContextOptimizer().optimize(
            text,
            max_chars=200,
        )
        self.assertLessEqual(
            report["final_chars"],
            200,
        )

    def test_state_merge_latest(self):
        report = StateMerger().merge(
            {"value": 1},
            [{"value": 2}],
            strategy="latest",
        )
        self.assertEqual(report.merged["value"], 2)
        self.assertEqual(len(report.conflicts), 1)

    def test_state_merge_preserve(self):
        report = StateMerger().merge(
            {"value": 1},
            [{"value": 2}],
            strategy="preserve",
        )
        self.assertEqual(report.merged["value"], 1)

    def test_guard(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "AI").mkdir()
            (root / "README.md").write_text(
                "# Test",
                encoding="utf-8",
            )
            report = ProjectGuardV2().audit(root)
            self.assertEqual(report["status"], "PASS")

    def test_manifest_and_changelog(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            file_path = root / "file.txt"
            file_path.write_text("one", encoding="utf-8")
            old = build_manifest(root)
            file_path.write_text("two", encoding="utf-8")
            new = build_manifest(root)
            changelog = generate_changelog(old, new)
            self.assertIn("`file.txt`", changelog)
