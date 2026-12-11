from __future__ import annotations

import ast
import hashlib
import io
import json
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
from laca.economizer import MSKILL_DAY_MS, SKILL_ACTIVE, SKILL_STALE, TokenEconomizer
from laca.ssd import (
    SSDController,
    _canonical_context_bytes,
    agent_read_context,
    compute_context_projection_sha256,
)

SEP = chr(47)


class Dev10DynamicPerimeterTests(unittest.TestCase):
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

    def _make_project(self, tmp: str, cid: str = "c-7f3a", context_ttl_ms: int = 60_000):
        proj = Path(tmp)
        proj.joinpath("src").mkdir()
        proj.joinpath("CANON").mkdir()
        proj.joinpath("tests").mkdir()
        proj.joinpath("src", "uart_decoder.py").write_text(
            "def decode_byte(v):\n    return v\n",
            encoding="utf-8",
        )
        proj.joinpath("CANON", "gold.v").write_text("module gold; endmodule\n", encoding="utf-8")
        proj.joinpath("tests", "test_uart.py").write_text(
            "import unittest\nfrom src.uart_decoder import decode_byte\n"
            "class T(unittest.TestCase):\n"
            "    def test_dec(self): self.assertEqual(decode_byte(9), 19)\n",
            encoding="utf-8",
        )
        ctrl = SSDController(proj)
        spec = {
            "contract": {
                "id": cid,
                "task": "decode UART byte deterministically",
                "scope": {"in": [f"src{SEP}uart_decoder.py"], "out": [f"CANON{SEP}", f"tests{SEP}"]},
                "acceptance": [
                    {
                        "id": "ac-u",
                        "kind": "command",
                        "cmd": ["python", "-m", "unittest", "discover", "-s", "tests"],
                        "expect": {"exit_code": 0},
                    }
                ],
                "on_fail": "revert_and_block",
                "idempotency_key": f"idem-{cid}",
                "ttl_ms": 600_000,
                "context_ttl_ms": context_ttl_ms,
                "profile": "python_test",
            }
        }
        locked = ctrl.propose_and_lock(spec, admin_credential=self.ADMIN_TOKEN)
        return proj, ctrl, locked

    def test_ast_zero_float_zero_div_and_zero_slash_in_dev10(self):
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
        self.assertNotIn(SEP, apply_patch_file.read_text(encoding="utf-8"))

    def test_p0_1_fresh_context_passes_and_stale_context_is_rejected_exit_13(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj, _, locked = self._make_project(tmp, cid="c-stale-1", context_ttl_ms=45_000)
            lease = locked["lease_token"]
            ctx_path = proj.joinpath("AI_OUT", "context_state.json")

            # 1. Fresh context passes start
            out_ok = io.StringIO()
            with redirect_stdout(out_ok):
                rc_ok = cli_main(["ssd", "--root", str(proj), "start", "c-stale-1", "--lease-token", lease])
            self.assertEqual(rc_ok, 0)

            # 2. Age context by 61 seconds (recomputing valid sha256 so only staleness triggers!)
            data = json.loads(ctx_path.read_bytes().decode("utf-8"))
            self.assertEqual(data["expires_at_ms"] - data["generated_at_ms"], 45_000)
            data["generated_at_ms"] -= 61_000
            data["expires_at_ms"] -= 61_000
            data["context_state_sha256"] = f"sha256:{compute_context_projection_sha256(data)}"
            ctx_path.write_bytes(_canonical_context_bytes(data))

            for cmd_argv in [
                ["ssd", "--root", str(proj), "start", "c-stale-1", "--lease-token", lease],
                ["ssd", "--root", str(proj), "signal-done", "c-stale-1", "--lease-token", lease],
                ["ssd", "--root", str(proj), "abort", "c-stale-1", "--lease-token", lease],
            ]:
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = cli_main(cmd_argv)
                self.assertEqual(rc, 13)
                parsed_err = json.loads(err.getvalue())
                self.assertEqual(parsed_err["error_code"], "STALE_CONTEXT")
                self.assertTrue(parsed_err["must_acknowledge"])

    def test_p0_2_signal_done_on_reverted_or_wrong_contract_raises_exit_13_and_abort_allowed_in_reverting(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj, ctrl, locked = self._make_project(tmp, cid="c-rev-1")
            lease = locked["lease_token"]

            # Calling signal-done BEFORE start (state=LOCKED, no START.json) -> INVALID_STATE exit 13
            err_pre = io.StringIO()
            with redirect_stderr(err_pre):
                rc_pre = cli_main(["ssd", "--root", str(proj), "signal-done", "c-rev-1", "--lease-token", lease])
            self.assertEqual(rc_pre, 13)
            self.assertEqual(json.loads(err_pre.getvalue())["error_code"], "INVALID_STATE")

            # Start -> bad edit -> signal-done -> verify FAILS and auto-reverts to BLOCKED
            with redirect_stdout(io.StringIO()):
                cli_main(["ssd", "--root", str(proj), "start", "c-rev-1", "--lease-token", lease])
            Path(locked["staging_dir"]).joinpath("src", "uart_decoder.py").write_text(
                "def decode_byte(v):\n    return 0\n", encoding="utf-8"
            )
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["ssd", "--root", str(proj), "signal-done", "c-rev-1", "--lease-token", lease]), 0)

            ver = ctrl.verify("c-rev-1", admin_credential=self.ADMIN_TOKEN)
            self.assertEqual(ver["status"], "FAIL")
            self.assertEqual(ver["state"], "BLOCKED")

            # Second signal-done on already REVERTED/BLOCKED contract -> INVALID_STATE exit 13
            err_post = io.StringIO()
            with redirect_stderr(err_post):
                rc_post = cli_main(["ssd", "--root", str(proj), "signal-done", "c-rev-1", "--lease-token", lease])
            self.assertEqual(rc_post, 13)
            self.assertEqual(json.loads(err_post.getvalue())["error_code"], "INVALID_STATE")

            # Wrong contract_id -> CONTRACT_NOT_FOUND exit 13
            err_nf = io.StringIO()
            with redirect_stderr(err_nf):
                rc_nf = cli_main(["ssd", "--root", str(proj), "signal-done", "c-other", "--lease-token", lease])
            self.assertEqual(rc_nf, 13)
            self.assertEqual(json.loads(err_nf.getvalue())["error_code"], "CONTRACT_NOT_FOUND")

            # Escape hatch: ssd abort MUST be allowed when context state is REVERTING
            ctx_path = proj.joinpath("AI_OUT", "context_state.json")
            data = json.loads(ctx_path.read_bytes().decode("utf-8"))
            data["active_contract"]["state"] = "REVERTING"
            data["context_state_sha256"] = f"sha256:{compute_context_projection_sha256(data)}"
            ctx_path.write_bytes(_canonical_context_bytes(data))

            out_ab = io.StringIO()
            with redirect_stdout(out_ab):
                rc_ab = cli_main(["ssd", "--root", str(proj), "abort", "c-rev-1", "--lease-token", lease])
            self.assertEqual(rc_ab, 0)

    def test_p1_1_real_e2e_vectors_deepseek_kimi_fence_windows_paths_and_malformed_exit_2(self):
        repo_root = Path(__file__).resolve().parents[1]
        tv_dir = repo_root.joinpath("test-vectors")
        apply_script = repo_root.joinpath("scripts", "apply_patch.py")

        for vec_name in ("deepseek-web-real-1.txt", "kimi-chat-real-1.txt", "windows-paths-1.txt"):
            with self.subTest(vector=vec_name), tempfile.TemporaryDirectory() as tmp:
                proj, ctrl, locked = self._make_project(tmp, cid="c-7f3a")
                lease = locked["lease_token"]
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["ssd", "--root", str(proj), "start", "c-7f3a", "--lease-token", lease]), 0)

                out_ap = io.StringIO()
                with redirect_stdout(out_ap):
                    rc_ap = cli_main([
                        "ssd", "--root", str(proj), "apply-patch",
                        str(tv_dir.joinpath(vec_name)),
                        "--lease-token", lease,
                        "--agent-id", f"vec-{vec_name}",
                        "--signal-done",
                    ])
                self.assertEqual(rc_ap, 0)
                ver = ctrl.verify("c-7f3a", admin_credential=self.ADMIN_TOKEN)
                self.assertEqual(ver["status"], "PASS")
                self.assertEqual(ver["state"], "COMMITTED")
                self.assertIn("(v * 2) + 1", proj.joinpath("src", "uart_decoder.py").read_text(encoding="utf-8"))

        # Negative vector: malformed-1.txt must fail with exit 2 and PATCH_PARSE_ERROR
        with tempfile.TemporaryDirectory() as tmp:
            proj, _, _ = self._make_project(tmp, cid="c-7f3a")
            proc = subprocess.run(
                [sys.executable, "-B", str(apply_script), str(tv_dir.joinpath("malformed-1.txt")), "--root", str(proj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stderr)["error_code"], "PATCH_PARSE_ERROR")

    def test_p1_2_context_state_sha256_is_platform_independent_lf_vs_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj, _, _ = self._make_project(tmp, cid="c-parity-1")
            ctx_path = proj.joinpath("AI_OUT", "context_state.json")
            raw_on_disk = ctx_path.read_bytes()
            # Disk output written via wb MUST contain zero CRLF sequences and pure ASCII
            self.assertNotIn(b"\r\n", raw_on_disk)
            raw_on_disk.decode("ascii")

            lf_loaded = json.loads(raw_on_disk.decode("utf-8"))
            sha_lf = compute_context_projection_sha256(lf_loaded)

            # Corrupt file line endings to Windows CRLF on disk -> agent_read_context still validates identically!
            crlf_bytes = raw_on_disk.replace(b"\n", b"\r\n")
            ctx_path.write_bytes(crlf_bytes)
            crlf_loaded = agent_read_context(proj, check_freshness=True)
            sha_crlf = compute_context_projection_sha256(crlf_loaded)
            self.assertEqual(sha_lf, sha_crlf)

    def test_p2_2_micro_skill_ttl_expiry_moves_to_stale_and_reactivates(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            econ = TokenEconomizer(proj)
            for sid in ("s1", "s2", "s3"):
                econ.record_execution(session_id=sid, scope="tests", command="pytest", exit_code=1, stderr_text="missing")
                res = econ.record_execution(session_id=sid, scope="tests", command="python -m pytest", exit_code=0)
            skey = res["micro_skill_update"]["skill_key"]
            self.assertEqual(len(econ.active_skills_for_context()), 1)

            # Age activated_at_ms by 31 days (> default 30 days TTL)
            past_ms = econ._now_ms() - (31 * MSKILL_DAY_MS)
            with closing_sqlite(econ.db_path) as db:
                db.execute("UPDATE micro_skills SET activated_at_ms=? WHERE skill_key=?", (past_ms, skey))
                db.commit()

            # Expired rule is excluded from active context and export_context_projection
            self.assertEqual(econ.active_skills_for_context(), [])
            ctrl = SSDController(proj)
            ctx_proj = ctrl.export_context_projection()
            self.assertEqual(ctx_proj["micro_skills"], [])

            # Visible in `economizer skills --all` under `stale_skills` with effective_state == STALE
            out_all = io.StringIO()
            with redirect_stdout(out_all):
                rc_all = cli_main(["economizer", "--root", str(proj), "skills", "--all"])
            self.assertEqual(rc_all, 0)
            all_payload = json.loads(out_all.getvalue())
            self.assertEqual(len(all_payload["stale_skills"]), 1)
            self.assertEqual(all_payload["stale_skills"][0]["effective_state"], SKILL_STALE)

            # Re-confirm across 3 fresh sessions -> reactivates to ACTIVE with fresh activated_at_ms!
            for sid in ("r1", "r2", "r3"):
                econ.record_execution(session_id=sid, scope="tests", command="pytest", exit_code=1, stderr_text="missing")
                econ.record_execution(session_id=sid, scope="tests", command="python -m pytest", exit_code=0)
            active_now = econ.active_skills_for_context()
            self.assertEqual(len(active_now), 1)
            self.assertEqual(active_now[0]["effective_state"], SKILL_ACTIVE)
            self.assertGreater(active_now[0]["activated_at_ms"], past_ms)


from contextlib import contextmanager

@contextmanager
def closing_sqlite(path: Path):
    conn = sqlite3.connect(path)
    try:
        yield conn
    finally:
        conn.close()


if __name__ == "__main__":
    unittest.main()
