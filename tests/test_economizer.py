from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from laca.economizer import (
    LOOP_ALLOW,
    LOOP_HALT,
    LOOP_REDIRECT,
    SKILL_ACTIVE,
    SKILL_CANDIDATE,
    SKILL_QUARANTINED,
    SKILL_WEAKENED,
    TokenEconomizer,
    compute_error_signature,
)
from laca.environment import EnvironmentProfiler
from laca.knowledge_state import KnowledgeState
from laca.vpack_bridge import build_vpack_projection
from laca.workspace import ProjectWorkspace


class TokenEconomizerTests(unittest.TestCase):
    def test_ast_zero_float_and_zero_div_in_economizer_and_tests(self):
        repo_root = Path(__file__).resolve().parents[1]
        targets = [
            repo_root.joinpath("AI", "src", "laca", "economizer.py"),
            Path(__file__).resolve(),
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            forbidden_type = "flo" + "at"
            float_nodes = [
                node for node in ast.walk(tree)
                if (isinstance(node, ast.Constant) and type(node.value).__name__ == forbidden_type)
                or (isinstance(node, ast.Name) and node.id == forbidden_type)
            ]
            div_nodes = [
                node for node in ast.walk(tree)
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
            ]
            self.assertEqual(float_nodes, [], f"float detected in {path.name}")
            self.assertEqual(div_nodes, [], f"ast.Div '/' detected in {path.name}")

    def test_micro_skills_require_three_distinct_sessions_and_degrade_authority(self):
        with tempfile.TemporaryDirectory() as tmp:
            econ = TokenEconomizer(tmp)
            # Same noisy session repeated 3 times must stay CANDIDATE (count=1)
            for _ in range(3):
                econ.record_execution(session_id="s1", scope="tests", command="pytest", exit_code=1, stderr_text="pytest not found")
                res = econ.record_execution(session_id="s1", scope="tests", command="python -m pytest", exit_code=0)
            self.assertEqual(res["micro_skill_update"]["confirm_count"], 1)
            self.assertEqual(res["micro_skill_update"]["authority_state"], SKILL_CANDIDATE)

            # Session 2 -> still CANDIDATE (count=2)
            econ.record_execution(session_id="s2", scope="tests", command="pytest", exit_code=1, stderr_text="pytest not found")
            res2 = econ.record_execution(session_id="s2", scope="tests", command="python -m pytest", exit_code=0)
            self.assertEqual(res2["micro_skill_update"]["confirm_count"], 2)
            self.assertEqual(res2["micro_skill_update"]["authority_state"], SKILL_CANDIDATE)

            # Session 3 -> promoted to ACTIVE (k=3)
            econ.record_execution(session_id="s3", scope="tests", command="pytest", exit_code=1, stderr_text="pytest not found")
            res3 = econ.record_execution(session_id="s3", scope="tests", command="python -m pytest", exit_code=0)
            self.assertEqual(res3["micro_skill_update"]["confirm_count"], 3)
            self.assertEqual(res3["micro_skill_update"]["authority_state"], SKILL_ACTIVE)

            # Canonical command fails once -> WEAKENED; passes -> recovers to ACTIVE
            fail1 = econ.record_execution(session_id="s4", scope="tests", command="python -m pytest", exit_code=2, stderr_text="collection error")
            self.assertEqual(fail1["micro_skill_update"]["authority_state"], SKILL_WEAKENED)
            recov = econ.record_execution(session_id="s4", scope="tests", command="python -m pytest", exit_code=0)
            self.assertEqual(recov["micro_skill_update"]["authority_state"], SKILL_ACTIVE)

            # Canonical command fails twice consecutively -> WEAKENED -> QUARANTINED
            econ.record_execution(session_id="s5", scope="tests", command="python -m pytest", exit_code=2, stderr_text="bad flag")
            fail2 = econ.record_execution(session_id="s5", scope="tests", command="python -m pytest", exit_code=2, stderr_text="bad flag")
            self.assertEqual(fail2["micro_skill_update"]["authority_state"], SKILL_QUARANTINED)
            # Quarantined skill is preserved in history but omitted from active context lines
            self.assertEqual(len(econ.list_skills(states=(SKILL_QUARANTINED,))), 1)
            self.assertEqual(econ.list_skills(states=(SKILL_ACTIVE, SKILL_WEAKENED)), [])

    def test_tool_bitmask_profiles_and_idle_pruning(self):
        with tempfile.TemporaryDirectory() as tmp:
            econ = TokenEconomizer(tmp)
            econ.register_tool("fs_read", category="core_fs", schema_chars=400, pinned=True)
            econ.register_tool("gcc_c11", category="native_build", schema_chars=600)
            econ.register_tool("verilator", category="hdl_sim", schema_chars=800)
            econ.register_tool("web_search_mcp", category="web_mcp", schema_chars=1600)
            econ.register_tool("browser_dom", category="browser_ui", schema_chars=2000)

            # Turn-0 profile filtering for c11_build strips web_mcp, browser_ui, and hdl_sim
            c11_mask = econ.compute_tool_mask(profile="c11_build")
            self.assertEqual(c11_mask["active_tools"], ["fs_read", "gcc_c11"])
            self.assertEqual(c11_mask["active_mask"], (1 << 0) | (1 << 1))
            self.assertIn("web_search_mcp", c11_mask["filtered_by_profile"])
            self.assertGreater(c11_mask["estimated_saved_schema_tokens"], 0)

            # Idle pruning rule A: 10 prompts across 2 sessions prunes unused unpinned tools
            for _ in range(5):
                econ.record_prompt_turn(session_id="sess-A", invoked_tools=["gcc_c11"])
            for _ in range(5):
                out = econ.record_prompt_turn(session_id="sess-B", invoked_tools=["gcc_c11"])
            self.assertIn("web_search_mcp", out["newly_pruned"])
            self.assertIn("browser_dom", out["newly_pruned"])
            self.assertNotIn("fs_read", out["newly_pruned"])  # pinned
            self.assertNotIn("gcc_c11", out["newly_pruned"])  # actively used

            full_after = econ.compute_tool_mask(profile="full")
            self.assertEqual(full_after["active_tools"], ["fs_read", "gcc_c11"])
            self.assertIn("verilator", full_after["pruned_tools"])

            # Restore single tool and test rule B: 5 consecutive unused session boundaries
            econ.restore_tool("verilator")
            self.assertIn("verilator", econ.compute_tool_mask(profile="rtl_fpga")["active_tools"])
            for idx in range(5):
                econ.record_prompt_turn(session_id=f"s-{idx}", invoked_tools=["gcc_c11"], end_session=True)
            self.assertIn("verilator", econ.compute_tool_mask(profile="rtl_fpga")["pruned_tools"])

    def test_sha256_loop_guard_strips_volatile_noise_and_enforces_redirect_and_halt(self):
        sig_a = compute_error_signature(
            "src",
            1,
            "2026-12-11T17:10:01Z pid=4123 segfault at 0x7ffd89ab1234 in /tmp/tmp_build_991: undefined symbol rcore_tick",
        )
        sig_b = compute_error_signature(
            "src",
            1,
            "2026-12-11T17:15:44Z pid=9981 segfault at 0x7ffd0000cafe in /tmp/tmp_build_102: undefined symbol rcore_tick",
        )
        self.assertEqual(sig_a, sig_b)

        with tempfile.TemporaryDirectory() as tmp:
            econ = TokenEconomizer(tmp)
            r1 = econ.record_execution(session_id="s1", scope="src", command="gcc main.c", exit_code=1, stderr_text="pid=111 error at 0x1234: missing header")
            self.assertEqual(r1["loop_guard"]["action"], LOOP_ALLOW)
            self.assertTrue(econ.check_command_allowed("src", "gcc main.c")["allowed"])

            r2 = econ.record_execution(session_id="s1", scope="src", command="gcc main.c", exit_code=1, stderr_text="pid=222 error at 0xabcd: missing header")
            self.assertEqual(r2["loop_guard"]["action"], LOOP_REDIRECT)
            self.assertFalse(econ.check_command_allowed("src", "gcc main.c")["allowed"])
            # Different command is allowed under REDIRECT
            self.assertTrue(econ.check_command_allowed("src", "gcc -Iinclude main.c")["allowed"])

            r3 = econ.record_execution(session_id="s1", scope="src", command="gcc main.c", exit_code=1, stderr_text="pid=333 error at 0xbeef: missing header")
            self.assertEqual(r3["loop_guard"]["action"], LOOP_HALT)
            self.assertFalse(econ.check_command_allowed("src", "gcc main.c")["allowed"])

            # Passing command clears the streak
            r_ok = econ.record_execution(session_id="s1", scope="src", command="gcc -Iinclude main.c", exit_code=0)
            self.assertEqual(r_ok["loop_guard"]["action"], LOOP_ALLOW)
            self.assertEqual(econ.active_loop_alerts(), [])

    def test_integration_with_env_run_workspace_knowledge_state_vpack_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.joinpath("src").mkdir()
            root.joinpath("src", "app.py").write_text("x = 1\n", encoding="utf-8")

            ws = ProjectWorkspace(root)
            ws.initialize()
            state = KnowledgeState(root)
            state.checkpoint()

            profiler = EnvironmentProfiler(root)
            fail_cmd = [sys.executable, "-c", "import sys; sys.stderr.write('compile error E42\\n'); sys.exit(2)"]
            a1 = profiler.run(fail_cmd, tool="python", session_id="int-1", guard_loops=True)
            self.assertEqual(a1["exit_code"], 2)
            self.assertEqual(a1["loop_guard"]["action"], LOOP_ALLOW)

            a2 = profiler.run(fail_cmd, tool="python", session_id="int-1", guard_loops=True)
            self.assertEqual(a2["exit_code"], 2)
            self.assertEqual(a2["loop_guard"]["action"], LOOP_REDIRECT)

            # Third identical execution with guard_loops=True is blocked pre-flight (exit_code=75)
            a3 = profiler.run(fail_cmd, tool="python", session_id="int-1", guard_loops=True)
            self.assertEqual(a3["exit_code"], 75)
            self.assertEqual(a3["attribution"], "blocked_by_loop_guard")

            # Workspace context surfaces LoopGuard as a mandatory blocker
            ctx = ws.build_context("session-check", budget_tokens=600)
            self.assertIn("LoopGuard REDIRECT", ctx["text"])

            # KnowledgeState restore_context includes loop guard warning
            resumed = state.restore_context("fix compile", budget_tokens=500)
            self.assertIn("loop guard REDIRECT", resumed["text"])

            # V-PACK projection includes ECONOMIZER_STATE and passes SHA-256 integrity
            proj = build_vpack_projection(root)
            self.assertIsNotNone(proj["ECONOMIZER_STATE"])
            self.assertEqual(proj["ECONOMIZER_STATE"]["arithmetic_policy"], "ZERO_FLOAT_INTEGER_ONLY")
            self.assertFalse(proj["ECONOMIZER_STATE"]["judge_model_used"])
            expected_hash = proj["INTEGRITY"]["projection_hash"]
            proj["INTEGRITY"]["projection_hash"] = None
            actual_hash = hashlib.sha256(
                json.dumps(proj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            self.assertEqual(expected_hash, actual_hash)

            # CLI smoke check through laca.cli
            repo_root = Path(__file__).resolve().parents[1]
            cli_env = dict(**__import__("os").environ)
            cli_env["PYTHONPATH"] = str(repo_root.joinpath("AI", "src"))
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "laca.cli", "economizer", "--root", str(root), "status"],
                env=cli_env,
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["status"], "PASS")
            self.assertEqual(parsed["arithmetic_policy"], "ZERO_FLOAT_INTEGER_ONLY")


if __name__ == "__main__":
    unittest.main()
