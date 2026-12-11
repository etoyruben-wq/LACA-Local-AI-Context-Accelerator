from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import laca.coordination as coordination_module
from laca.economizer import SKILL_ACTIVE, SKILL_QUARANTINED, TokenEconomizer
from laca.knowledge_state import KnowledgeState
from laca.ssd import SSDController, parse_contract_text, validate_contract
from laca.vpack_bridge import build_vpack_projection
from laca.workspace import ProjectWorkspace


class SSDEnforcementTests(unittest.TestCase):
    ADMIN_TOKEN = "operator-admin-0123456789abcdef0123456789abcd"

    def setUp(self):
        self._admin_dir = tempfile.TemporaryDirectory()
        self._admin_hash_path = Path(self._admin_dir.name).joinpath("coord_admin_token.sha256")
        self._admin_hash_path.write_text(
            hashlib.sha256(self.ADMIN_TOKEN.encode("utf-8")).hexdigest(),
            encoding="ascii",
        )
        self._admin_hash_path.chmod(0o600)
        self._patcher = patch.object(coordination_module, "ADMIN_HASH_PATH", self._admin_hash_path)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._admin_dir.cleanup()

    def test_ast_zero_float_and_zero_div_in_ssd_and_tests(self):
        repo_root = Path(__file__).resolve().parents[1]
        targets = [
            repo_root.joinpath("AI", "src", "laca", "ssd.py"),
            repo_root.joinpath("AI", "src", "laca", "economizer.py"),
            Path(__file__).resolve(),
        ]
        forbidden_type = "flo" + "at"
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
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
            self.assertEqual(div_nodes, [], f"ast.Div detected in {path.name}")

    def test_economizer_admin_commands_block_without_admin_token_and_audit_with_token(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            econ = TokenEconomizer(proj)
            econ.register_tool("browser_mcp", category="browser_ui", schema_chars=800)
            for idx in range(5):
                econ.record_prompt_turn(session_id=f"s{idx}", invoked_tools=[], end_session=True)
            self.assertIn("browser_mcp", econ.compute_tool_mask("full")["pruned_tools"])

            for sid in ("a1", "a2", "a3"):
                econ.record_execution(session_id=sid, scope="tests", command="pytest", exit_code=1, stderr_text="err")
                res = econ.record_execution(session_id=sid, scope="tests", command="python -m pytest", exit_code=0)
            skey = res["micro_skill_update"]["skill_key"]
            self.assertEqual(res["micro_skill_update"]["authority_state"], SKILL_ACTIVE)

            econ.record_execution(session_id="loop", scope="src", command="gcc a.c", exit_code=1, stderr_text="err1")
            econ.record_execution(session_id="loop", scope="src", command="gcc a.c", exit_code=1, stderr_text="err1")
            self.assertEqual(len(econ.active_loop_alerts()), 1)

            # Call CLI via in-process main with patched ADMIN_HASH_PATH: missing token -> SystemExit(13)
            from laca.cli import main as cli_main

            with patch.dict(os.environ, {"LACA_COORD_ADMIN_TOKEN": ""}, clear=False):
                for argv in [
                    ["economizer", "--root", str(proj), "loop-reset"],
                    ["economizer", "--root", str(proj), "tools-restore", "browser_mcp"],
                    ["economizer", "--root", str(proj), "skill-set", skey, "--state", SKILL_QUARANTINED],
                ]:
                    with self.assertRaises(SystemExit) as ctx:
                        cli_main(argv)
                    self.assertEqual(ctx.exception.code, 13)

            # Wrong token -> SystemExit(13)
            with patch.dict(os.environ, {"LACA_COORD_ADMIN_TOKEN": "wrong-secret-0000000000000000000000"}, clear=False):
                with self.assertRaises(SystemExit) as ctx:
                    cli_main(["economizer", "--root", str(proj), "loop-reset"])
                self.assertEqual(ctx.exception.code, 13)

            # Valid operator admin token -> succeeds and records 3 audit rows in coordination.sqlite
            with patch.dict(os.environ, {"LACA_COORD_ADMIN_TOKEN": self.ADMIN_TOKEN}, clear=False):
                self.assertEqual(cli_main(["economizer", "--root", str(proj), "loop-reset"]), 0)
                self.assertEqual(cli_main(["economizer", "--root", str(proj), "tools-restore", "browser_mcp"]), 0)
                self.assertEqual(cli_main(["economizer", "--root", str(proj), "skill-set", skey, "--state", SKILL_QUARANTINED]), 0)

            self.assertEqual(econ.active_loop_alerts(), [])
            self.assertIn("browser_mcp", econ.compute_tool_mask("full")["active_tools"])
            self.assertEqual(len(econ.list_skills(states=(SKILL_QUARANTINED,))), 1)
            self.assertEqual(SSDController(proj).status()["admin_audit_events"], 3)

    def test_yaml_and_json_contract_parser_and_profile_rejection(self):
        yaml_manifest = """
# ssd-contract-v1
contract:
  id: "auto"
  task: "decode UART frame and emit to buffer"
  scope:
    in: ["src/foo.py"]
    out: ["CANON/", "tests/"]
    max_files_touched: 2
    max_lines_changed: 100
  acceptance:
    - { id: "a1", kind: "command", cmd: ["python", "-m", "unittest"], expect: {exit_code: 0, timeout_ms: 30000} }
    - id: "a2"
      kind: "check"
      check: "hash_unchanged"
      paths: ["CANON/", "tests/"]
      against: "scope.baseline"
  on_fail: "revert_and_block"
  idempotency_key: "foo-v1"
  ttl_ms: 1800000
  profile: "python_test"
"""
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            proj.joinpath("src").mkdir()
            proj.joinpath("CANON").mkdir()
            proj.joinpath("tests").mkdir()
            proj.joinpath("CANON", "proto.v").write_text("module proto; endmodule\n", encoding="utf-8")
            proj.joinpath("tests", "test_foo.py").write_text("import unittest\n", encoding="utf-8")

            parsed = parse_contract_text(yaml_manifest)
            validated = validate_contract(proj, parsed)
            self.assertEqual(validated["idempotency_key"], "foo-v1")
            self.assertIn("CANON/proto.v", validated["scope"]["baseline"])
            self.assertIn("tests/test_foo.py", validated["scope"]["baseline"])

            # Profile mismatch: python_test profile must reject contract touching .v or invoking iverilog
            ctrl = SSDController(proj)
            bad_hdl_contract = {
                "contract": {
                    "id": "hdl-in-py-profile",
                    "task": "illegal hdl build under python_test",
                    "scope": {"in": ["src/core.v"], "out": ["CANON/"]},
                    "acceptance": [{"id": "sim", "kind": "command", "cmd": ["iverilog", "src/core.v"], "expect": {"exit_code": 0}}],
                    "on_fail": "revert_and_block",
                    "idempotency_key": "hdl-illegal-1",
                    "ttl_ms": 60000,
                    "profile": "python_test",
                }
            }
            rejected = ctrl.propose_and_lock(bad_hdl_contract, admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(rejected["state"], "REJECTED")

    def test_full_ssd_lifecycle_overlay_verify_commit_and_vpack_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            proj.joinpath("src").mkdir()
            proj.joinpath("CANON").mkdir()
            proj.joinpath("tests").mkdir()
            proj.joinpath("src", "calc.py").write_text("def mul3(x):\n    return 0\n", encoding="utf-8")
            proj.joinpath("CANON", "spec.txt").write_text("IMMUTABLE_CANON_V1\n", encoding="utf-8")
            proj.joinpath("tests", "test_calc.py").write_text(
                "import unittest\nfrom src.calc import mul3\n"
                "class T(unittest.TestCase):\n"
                "    def test_mul3(self): self.assertEqual(mul3(7), 21)\n",
                encoding="utf-8",
            )
            KnowledgeState(proj).checkpoint()
            ProjectWorkspace(proj).initialize()

            ctrl = SSDController(proj)
            contract = {
                "contract": {
                    "id": "c-pass-1",
                    "task": "implement mul3 deterministically",
                    "scope": {
                        "in": ["src/calc.py"],
                        "out": ["CANON/", "tests/"],
                        "max_files_touched": 1,
                        "max_lines_changed": 20,
                    },
                    "acceptance": [
                        {
                            "id": "ac-unit",
                            "kind": "command",
                            "cmd": ["python", "-m", "unittest", "discover", "-s", "tests"],
                            "expect": {"exit_code": 0, "timeout_ms": 30000},
                        },
                        {"id": "ac-canon", "kind": "check", "check": "hash_unchanged", "paths": ["CANON/", "tests/"]},
                        {"id": "ac-subset", "kind": "check", "check": "modified_files_subset_of", "subset": "scope.in"},
                    ],
                    "on_fail": "revert_and_block",
                    "idempotency_key": "calc-mul3-v1",
                    "ttl_ms": 600000,
                    "profile": "python_test",
                }
            }
            locked = ctrl.propose_and_lock(contract, admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(locked["state"], "LOCKED")

            # Duplicate idempotency_key while LOCKED must be refused
            with self.assertRaises(ValueError):
                ctrl.propose_and_lock({**contract["contract"], "id": "c-dup"}, admin_credential=self.ADMIN_TOKEN)

            # Agent cannot start with wrong lease_token
            with self.assertRaises(PermissionError):
                ctrl.start_execution("c-pass-1", lease_token="forged-token")

            ctrl.start_execution("c-pass-1", lease_token=locked["lease_token"])

            # Agent edits ONLY inside staging/contract-c-pass-1/src/calc.py (live src/calc.py untouched!)
            staged_calc = Path(locked["staging_dir"]).joinpath("src", "calc.py")
            staged_calc.write_text("def mul3(x):\n    return x * 3\n", encoding="utf-8")
            self.assertIn("return 0", proj.joinpath("src", "calc.py").read_text(encoding="utf-8"))

            # Agent without admin token cannot verify/approve its own work
            with self.assertRaises(PermissionError):
                ctrl.verify("c-pass-1", admin_credential="agent-token-attempt")

            # Verifier runs isolated overlay acceptance -> PASS -> promotes staging to live src/calc.py
            ver = ctrl.verify("c-pass-1", admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(ver["status"], "PASS")
            self.assertEqual(ver["state"], "COMMITTED")
            self.assertIn("return x * 3", proj.joinpath("src", "calc.py").read_text(encoding="utf-8"))

            # V-PACK projection carries CONTRACT_STATE with verified SHA-256
            proj_vpack = build_vpack_projection(proj)
            self.assertEqual(proj_vpack["CONTRACT_STATE"]["counts_by_state"]["COMMITTED"], 1)
            expected_sha = proj_vpack["INTEGRITY"]["projection_hash"]
            proj_vpack["INTEGRITY"]["projection_hash"] = None
            actual_sha = hashlib.sha256(
                json.dumps(proj_vpack, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            self.assertEqual(expected_sha, actual_sha)

    def test_scope_out_tamper_auto_revert_and_acceptance_loop_halt_ignores_flag_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            proj.joinpath("src").mkdir()
            proj.joinpath("CANON").mkdir()
            proj.joinpath("tests").mkdir()
            orig_code = "def decode(x):\n    return x\n"
            proj.joinpath("src", "decoder.py").write_text(orig_code, encoding="utf-8")
            orig_hash = hashlib.sha256(orig_code.encode("utf-8")).hexdigest()
            proj.joinpath("CANON", "ref.txt").write_text("GOLD\n", encoding="utf-8")
            proj.joinpath("tests", "test_dec.py").write_text(
                "import unittest\nfrom src.decoder import decode\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self): self.assertEqual(decode(4), 16)\n",
                encoding="utf-8",
            )
            ws = ProjectWorkspace(proj)
            ws.initialize()
            ctrl = SSDController(proj)

            # Set on_fail = block_only initially to prove streak=3 overrides it to revert_and_block!
            for attempt in (1, 2, 3):
                cid = f"c-fail-{attempt}"
                spec = {
                    "contract": {
                        "id": cid,
                        "task": "fix decode",
                        "scope": {"in": ["src/decoder.py"], "out": ["CANON/", "tests/"]},
                        "acceptance": [
                            {
                                "id": "ac-1",
                                "kind": "command",
                                # Different flags (-v / -q / -f) each run — semantic key (idem_key, 0) still increments!
                                "cmd": ["python", "-m", "unittest", "-v" if attempt == 1 else ("-q" if attempt == 2 else "-f"), "tests/test_dec.py"],
                                "expect": {"exit_code": 0},
                            }
                        ],
                        "on_fail": "block_only",
                        "idempotency_key": f"uart-decode-shared-slot" if attempt == 1 else f"uart-decode-shared-slot",
                        "ttl_ms": 600000,
                        "profile": "python_test",
                    }
                }
                # Cancel/close previous BLOCKED idempotency holder before opening next attempt if needed
                if attempt > 1:
                    with ctrl._sqlite(ctrl.coord_db) as db:
                        db.execute("UPDATE ssd_contracts SET state='REVERTED' WHERE contract_id=?", (f"c-fail-{attempt - 1}",))
                locked = ctrl.propose_and_lock(spec, admin_credential=self.ADMIN_TOKEN)
                ctrl.start_execution(cid, lease_token=locked["lease_token"])
                # Write bad implementation in staging (and simulate direct live write on attempt 3 to prove auto-revert restores live!)
                Path(locked["staging_dir"]).joinpath("src", "decoder.py").write_text(
                    f"def decode(x):\n    return {attempt}\n", encoding="utf-8"
                )
                if attempt == 3:
                    proj.joinpath("src", "decoder.py").write_text("CORRUPTED_LIVE\n", encoding="utf-8")
                ver = ctrl.verify(cid, admin_credential=self.ADMIN_TOKEN)
                self.assertEqual(ver["status"], "FAIL")
                if attempt == 2:
                    self.assertEqual(ver["evidence"]["acceptance_results"][0]["acceptance_loop_action"], "REDIRECT")
                    self.assertEqual(ver["on_fail_applied"], "block_only")
                elif attempt == 3:
                    # Streak=3 -> HALT overrides block_only -> forces revert_and_block!
                    self.assertEqual(ver["evidence"]["acceptance_results"][0]["acceptance_loop_action"], "HALT")
                    self.assertEqual(ver["on_fail_applied"], "revert_and_block")

            # Live src/decoder.py is deterministically restored byte-for-byte from backups!
            self.assertEqual(
                hashlib.sha256(proj.joinpath("src", "decoder.py").read_bytes()).hexdigest(),
                orig_hash,
            )
            # Workspace context surfaces AcceptanceLoop HALT as mandatory blocker
            ctx = ws.build_context("s-halt", budget_tokens=600)
            self.assertIn("AcceptanceLoop HALT", ctx["text"])


if __name__ == "__main__":
    unittest.main()
