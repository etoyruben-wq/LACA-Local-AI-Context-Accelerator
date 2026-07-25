import importlib.util
import tempfile
import unittest
from pathlib import Path


class TaskPriorityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_path = (
            Path(__file__).resolve().parents[1]
            / "AI"
            / "run.py"
        )
        spec = importlib.util.spec_from_file_location(
            "laca_run_for_test",
            run_path,
        )
        cls.module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(cls.module)

    def test_template_only(self):
        self.assertTrue(
            self.module.is_template_only_text(
                "# Task for AI\nWrite here the current task"
            )
        )

    def test_real_task(self):
        self.assertFalse(
            self.module.is_template_only_text(
                "Fix parser boundary validation and run tests."
            )
        )
