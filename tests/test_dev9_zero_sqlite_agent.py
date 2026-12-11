from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import laca.coordination as coordination_module
from laca.cli import main as cli_main
from laca.economizer import TokenEconomizer
from laca.knowledge_state import KnowledgeState
from laca.ssd import SSDController
from laca.workspace import ProjectWorkspace

SEP = chr(47)


class Dev9ZeroSqliteAgentTests(unittest.TestCase):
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

    def test_ast_zero_float_zero_div_and_zero_slash_in_apply_patch(self):
        repo_root = Path(__file__).resolve().parents[1]
        apply_patch_file = repo_root.joinpath("scripts", "apply_patch.py")
        targets = [
            repo_root.joinpath("AI", "src", "laca", "ssd.py"),
            repo_root.joinpath("AI", "src", "laca", "economizer.py"),
            apply_patch_file,
            Path(__file__).resolve(),
        ]
        forbidden_type = "flo" + "at"
        for path in targets:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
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

        # Extra strict check: apply_patch.py has ZERO raw slash characters even in f-strings or string literals
        apply_raw = apply_patch_file.read_text(encoding="utf-8")
        self.assertNotIn(SEP, apply_raw, "raw slash character found in apply_patch.py")

    def test_agent_lifecycle_succeeds_when_ai_state_sqlite_is_completely_noaccess(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            proj.joinpath("src").mkdir()
            proj.joinpath("CANON").mkdir()
            proj.joinpath("tests").mkdir()
            proj.joinpath("src", "frame.py").write_text("def parse_header(b):\n    return 0\n", encoding="utf-8")
            proj.joinpath("CANON", "wire.v").write_text("module wire_canon; endmodule\n", encoding="utf-8")
            proj.joinpath("tests", "test_frame.py").write_text(
                "import unittest\nfrom src.frame import parse_header\n"
                "class T(unittest.TestCase):\n"
                "    def test_hdr(self): self.assertEqual(parse_header(5), 15)\n",
                encoding="utf-8",
            )
            KnowledgeState(proj).checkpoint()
            ProjectWorkspace(proj).initialize()

            ctrl = SSDController(proj)
            contract = {
                "contract": {
                    "id": "c-zero-db-1",
                    "task": "implement parse_header without SQLite access",
                    "scope": {"in": [f"src{SEP}frame.py"], "out": [f"CANON{SEP}", f"tests{SEP}"]},
                    "acceptance": [
                        {
                            "id": "ac-1",
                            "kind": "command",
                            "cmd": ["python", "-m", "unittest", "discover", "-s", "tests"],
                            "expect": {"exit_code": 0, "timeout_ms": 30000},
                        },
                        {"id": "ac-2", "kind": "check", "check": "hash_unchanged", "paths": [f"CANON{SEP}", f"tests{SEP}"]},
                    ],
                    "on_fail": "revert_and_block",
                    "idempotency_key": "frame-hdr-v1",
                    "ttl_ms": 600000,
                    "profile": "python_test",
                }
            }
            locked = ctrl.propose_and_lock(contract, admin_credential=self.ADMIN_TOKEN)
            lease = locked["lease_token"]
            self.assertTrue(proj.joinpath("AI_OUT", "context_state.json").is_file())

            proj.joinpath("AI_STATE").chmod(0o000)
            proj.joinpath("backups").chmod(0o000)
            try:
                with patch.object(sqlite3, "connect", side_effect=PermissionError("NTFS_NOACCESS_AI_STATE")):
                    out_buf = io.StringIO()
                    with redirect_stdout(out_buf):
                        rc_ctx = cli_main(["ssd", "--root", str(proj), "context", "--json"])
                    self.assertEqual(rc_ctx, 0)
                    ctx_data = json.loads(out_buf.getvalue())
                    self.assertEqual(ctx_data["schema"], "ssd-context-v1")
                    self.assertEqual(ctx_data["active_contract"]["id"], "c-zero-db-1")

                    out_start = io.StringIO()
                    with redirect_stdout(out_start):
                        rc_start = cli_main([
                            "ssd", "--root", str(proj), "start", "c-zero-db-1",
                            "--lease-token", lease, "--agent-id", "deepseek-cli-s1",
                        ])
                    self.assertEqual(rc_start, 0)
                    self.assertTrue(Path(locked["staging_dir"]).joinpath("START.json").is_file())

                    Path(locked["staging_dir"]).joinpath("src", "frame.py").write_text(
                        "def parse_header(b):\n    return b * 3\n",
                        encoding="utf-8",
                    )

                    out_done = io.StringIO()
                    with redirect_stdout(out_done):
                        rc_done = cli_main([
                            "ssd", "--root", str(proj), "signal-done", "c-zero-db-1",
                            "--lease-token", lease, "--agent-id", "deepseek-cli-s1",
                            "--notes", "multiplied by 3 deterministically",
                        ])
                    self.assertEqual(rc_done, 0)
                    done_json = json.loads(Path(locked["staging_dir"]).joinpath("DONE.json").read_text(encoding="utf-8"))
                    self.assertEqual(done_json["schema"], "ssd-done-v1")
                    self.assertEqual(len(done_json["files_modified"]), 1)
            finally:
                proj.joinpath("AI_STATE").chmod(0o700)
                proj.joinpath("backups").chmod(0o700)

            ver = ctrl.verify("c-zero-db-1", admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(ver["status"], "PASS")
            self.assertEqual(ver["state"], "COMMITTED")
            self.assertIn("return b * 3", proj.joinpath("src", "frame.py").read_text(encoding="utf-8"))

            post_ctx = json.loads(proj.joinpath("AI_OUT", "context_state.json").read_text(encoding="utf-8"))
            self.assertEqual(post_ctx["active_contract"]["state"], "COMMITTED")

    def test_loop_guard_halt_blocks_agent_start_and_permits_zero_sqlite_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            proj.joinpath("src").mkdir()
            proj.joinpath("CANON").mkdir()
            proj.joinpath("src", "mod.py").write_text("x = 1\n", encoding="utf-8")
            proj.joinpath("CANON", "c.txt").write_text("C\n", encoding="utf-8")

            econ = TokenEconomizer(proj)
            for _ in range(3):
                econ.record_acceptance_outcome(
                    contract_key="halt-slot-1",
                    acceptance_idx=0,
                    scope=f"src{SEP}mod.py",
                    passed=False,
                    evidence_sha256="deadbeef",
                )

            ctrl = SSDController(proj)
            spec = {
                "contract": {
                    "id": "c-halt-1",
                    "task": "attempt under HALT",
                    "scope": {"in": [f"src{SEP}mod.py"], "out": [f"CANON{SEP}"]},
                    "acceptance": [{"id": "a1", "kind": "check", "check": "hash_unchanged", "paths": [f"CANON{SEP}"]}],
                    "on_fail": "revert_and_block",
                    "idempotency_key": "halt-slot-1",
                    "ttl_ms": 600000,
                    "profile": "python_test",
                }
            }
            locked = ctrl.propose_and_lock(spec, admin_credential=self.ADMIN_TOKEN)
            lease = locked["lease_token"]

            with patch.object(sqlite3, "connect", side_effect=PermissionError("NOACCESS")):
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_start = cli_main(["ssd", "--root", str(proj), "start", "c-halt-1", "--lease-token", lease])
                self.assertEqual(rc_start, 13)
                err_obj = json.loads(err_buf.getvalue())
                self.assertEqual(err_obj["error_code"], "LOOP_GUARD_HALT")
                self.assertTrue(err_obj["must_acknowledge"])

                out_ab = io.StringIO()
                with redirect_stdout(out_ab):
                    rc_ab = cli_main([
                        "ssd", "--root", str(proj), "abort", "c-halt-1",
                        "--lease-token", lease, "--reason", "halted_by_loop_guard",
                    ])
                self.assertEqual(rc_ab, 0)
                self.assertTrue(Path(locked["staging_dir"]).joinpath("ABORT.json").is_file())

            ver = ctrl.verify("c-halt-1", admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(ver["verdict"], "ABORTED")
            self.assertEqual(ver["state"], "BLOCKED")

    def test_chat_mode_apply_patch_applies_diff_rejects_scope_out_and_passes_verify(self):
        repo_root = Path(__file__).resolve().parents[1]
        apply_script = repo_root.joinpath("scripts", "apply_patch.py")

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            proj.joinpath("src").mkdir()
            proj.joinpath("CANON").mkdir()
            proj.joinpath("tests").mkdir()
            proj.joinpath("src", "uart.py").write_text(
                "def decode_byte(v):\n    return v\n",
                encoding="utf-8",
            )
            proj.joinpath("CANON", "gold.v").write_text("module gold; endmodule\n", encoding="utf-8")
            proj.joinpath("tests", "test_uart.py").write_text(
                "import unittest\nfrom src.uart import decode_byte\n"
                "class T(unittest.TestCase):\n"
                "    def test_dec(self): self.assertEqual(decode_byte(9), 19)\n",
                encoding="utf-8",
            )

            ctrl = SSDController(proj)
            spec = {
                "contract": {
                    "id": "c-chat-7",
                    "task": "patch uart via chat mode",
                    "scope": {"in": [f"src{SEP}uart.py"], "out": [f"CANON{SEP}", f"tests{SEP}"]},
                    "acceptance": [
                        {
                            "id": "ac-u",
                            "kind": "command",
                            "cmd": ["python", "-m", "unittest", "discover", "-s", "tests"],
                            "expect": {"exit_code": 0},
                        }
                    ],
                    "on_fail": "revert_and_block",
                    "idempotency_key": "chat-uart-v1",
                    "ttl_ms": 600000,
                    "profile": "python_test",
                }
            }
            locked = ctrl.propose_and_lock(spec, admin_credential=self.ADMIN_TOKEN)
            lease = locked["lease_token"]

            out_s = io.StringIO()
            with redirect_stdout(out_s):
                rc_s = cli_main(["ssd", "--root", str(proj), "start", "c-chat-7", "--lease-token", lease, "--agent-id", "kimi-chat-1"])
            self.assertEqual(rc_s, 0)

            bad_chat = (
                "<<<LACA_PATCH_BEGIN contract=c-chat-7>>>\n"
                f"--- a{SEP}CANON{SEP}gold.v\n"
                f"+++ b{SEP}CANON{SEP}gold.v\n"
                "@@ -1,1 +1,1 @@\n"
                "-module gold; endmodule\n"
                "+module pwned; endmodule\n"
                "<<<LACA_PATCH_END>>>\n"
            )
            bad_file = proj.joinpath("bad_response.txt")
            bad_file.write_text(bad_chat, encoding="utf-8")
            bad_proc = subprocess.run(
                [sys.executable, "-B", str(apply_script), str(bad_file), "--root", str(proj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(bad_proc.returncode, 13)
            self.assertEqual(json.loads(bad_proc.stderr)["error_code"], "SCOPE_OUT_VIOLATION")

            good_chat = (
                "Here is the deterministic fix:\n"
                "<<<LACA_PATCH_BEGIN contract=c-chat-7>>>\n"
                f"--- a{SEP}staging{SEP}contract-c-chat-7{SEP}src{SEP}uart.py\n"
                f"+++ b{SEP}staging{SEP}contract-c-chat-7{SEP}src{SEP}uart.py\n"
                "@@ -1,2 +1,2 @@\n"
                " def decode_byte(v):\n"
                "-    return v\n"
                "+    return (v * 2) + 1\n"
                "<<<LACA_PATCH_END>>>\n\n"
                "<<<LACA_NOTES_BEGIN>>>\n"
                "Changed: applied integer transform (v * 2) + 1.\n"
                "Verified: 0-float check ok.\n"
                "<<<LACA_NOTES_END>>>\n"
            )
            good_file = proj.joinpath("good_response.txt")
            good_file.write_text(good_chat, encoding="utf-8")
            good_proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(apply_script),
                    str(good_file),
                    "--root",
                    str(proj),
                    "--agent-id",
                    "kimi-chat-1",
                    "--lease-token",
                    lease,
                    "--signal-done",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            rep = json.loads(good_proc.stdout)
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["applied_files"], [f"src{SEP}uart.py"])
            self.assertTrue(Path(locked["staging_dir"]).joinpath("DONE.json").is_file())
            self.assertTrue(Path(locked["staging_dir"]).joinpath("agent_reasoning.log").is_file())

            bad_file.unlink()
            good_file.unlink()

            ver = ctrl.verify("c-chat-7", admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(ver["status"], "PASS")
            self.assertEqual(ver["state"], "COMMITTED")
            self.assertIn("(v * 2) + 1", proj.joinpath("src", "uart.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
