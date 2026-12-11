import hashlib
import json
import multiprocessing
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from laca.continuity import ContinuityLedger
from laca.workspace import ProjectWorkspace, StaleBaseError, WorkspaceError, hash_file


def _intent_worker(root, revision, barrier, queue):
    ws = ProjectWorkspace(root)
    ledger = ContinuityLedger(ws)
    barrier.wait()
    result = ledger.register_intent(
        "TASK-ONE", spec_id="SPEC", spec_revision=revision, owner=f"worker-{revision}",
        operation_id="OP-ONE", targets=["Unicode space/Звіт.JSON"], lease_seconds=60,
    )
    queue.put(result)


def _commit_worker(root, transaction_id, barrier, queue):
    ws = ProjectWorkspace(root)
    barrier.wait()
    try:
        result = ws.commit_transaction(transaction_id)
        queue.put({"status": result["status"], "transaction_id": transaction_id})
    except Exception as exc:  # process boundary intentionally serializes the refusal
        queue.put({"status": "REFUSED", "transaction_id": transaction_id, "reason": str(exc)})


def _before_write_child(root, task_id, lease_token, ready):
    ledger = ContinuityLedger(ProjectWorkspace(root))
    ledger.mark_started(task_id, lease_token, executor_pid=os.getpid())
    ready.set()
    time.sleep(120)


def _after_result_child(root, task_id, lease_token, ready):
    ws = ProjectWorkspace(root)
    ledger = ContinuityLedger(ws)
    ledger.mark_started(task_id, lease_token, executor_pid=os.getpid())
    (Path(root) / "after-result.txt").write_bytes(b"effect-once")
    ledger.record_result(task_id, lease_token, exit_code=0, command=["child"], side_effect_count=1)
    ready.set()
    time.sleep(120)


def _between_files_child(root, transaction_id, ready):
    ws = ProjectWorkspace(root)
    try:
        ws.commit_transaction(transaction_id, simulate_crash_after=1)
    except RuntimeError:
        ready.set()
        time.sleep(120)


class Dev5RecoveryTests(unittest.TestCase):
    def make_workspace(self, root):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        ws = ProjectWorkspace(root)
        ws.initialize()
        return ws

    def accept_revisions(self, ws, spec_id, count):
        ws.create_spec(spec_id, "Accepted recovery contract", "recover exactly once", ["preserve effects"])
        ws.accept_spec(spec_id, actor="reviewer")
        for revision in range(2, count + 1):
            ws.revise_spec(spec_id, actor="reviewer", reason=f"revision {revision}")
            ws.accept_spec(spec_id, actor="reviewer")

    def test_promised_digest_survives_result(self):
        for content, code in [(None,0),(b"wrong",0),(b"right",1),(b"right",0)]:
            with tempfile.TemporaryDirectory() as tmp:
                ws=self.make_workspace(tmp)
                self.accept_revisions(ws,"S",1)
                ledger=ContinuityLedger(ws)
                intent=ledger.register_intent("T",spec_id="S",spec_revision=1,owner="A",operation_id="O",targets=["report"],expected_sha256={"report":hashlib.sha256(b"right").hexdigest()})
                token=intent["lease_token"]
                ledger.mark_started("T",token)
                if content: (Path(tmp)/"report").write_bytes(content)
                ledger.record_result("T",token,exit_code=code)
                result=ContinuityLedger(ws).continue_task("T",executor_alive=False)
                self.assertEqual(result["task_state"]=="DONE",content==b"right" and code==0)

    def test_output_fingerprints_reverse_graph_and_selective_reverify(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            (root / "source.txt").write_text("source", encoding="utf-8")
            (root / "independent.txt").write_text("independent", encoding="utf-8")
            ws.add_recipe("step-3", command=["make", "report"], inputs=["source.txt"], outputs=["reports/report.json"])
            ws.add_recipe("step-4", command=["read", "report"], inputs=["reports/report.json"], outputs=["reports/summary.txt"])
            ws.add_recipe("step-5", command=["independent"], inputs=["independent.txt"], outputs=["other/result.txt"])

            attempt = ws.begin_verification("step-3", environment={"os": "Windows"})
            (root / "reports").mkdir()
            (root / "reports" / "report.json").write_text("{}", encoding="utf-8")
            run3 = ws.record_verification("step-3", exit_code=0, attempt_id=attempt["attempt_id"])
            self.assertEqual(run3["output_states"]["reports/report.json"]["before_status"], "MISSING_BEFORE")
            self.assertEqual(run3["output_states"]["reports/report.json"]["state"], "VERIFIED")

            attempt = ws.begin_verification("step-4")
            (root / "reports" / "summary.txt").write_text("ok", encoding="utf-8")
            ws.record_verification("step-4", exit_code=0, attempt_id=attempt["attempt_id"])
            attempt = ws.begin_verification("step-5")
            (root / "other").mkdir()
            (root / "other" / "result.txt").write_text("ok", encoding="utf-8")
            ws.record_verification("step-5", exit_code=0, attempt_id=attempt["attempt_id"])
            self.assertEqual(ws.stale_verifications(), [])

            graph = ws.verification_graph()
            self.assertIn({"path": "reports/report.json", "producer": "step-3", "consumer": "step-4"}, graph["edges"])
            (root / "reports" / "report.json").rename(root / "reports" / "renamed.json")
            stale = {item["recipe_id"]: item for item in ws.stale_verifications()}
            self.assertEqual(set(stale), {"step-3", "step-4"})
            self.assertNotIn("step-5", stale)
            self.assertTrue(any(reason["kind"] == "DELETED" for reason in stale["step-3"]["reasons"]))
            self.assertIn("step-3", stale["step-4"]["causal_chain"])

    def test_exit_zero_with_missing_promised_output_is_not_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = self.make_workspace(temp)
            ws.add_recipe("missing", command=["tool"], outputs=["promised.json"])
            attempt = ws.begin_verification("missing")
            run = ws.record_verification("missing", exit_code=0, attempt_id=attempt["attempt_id"])
            self.assertEqual(run["status"], "INCOMPLETE")
            self.assertEqual(run["output_states"]["promised.json"]["state"], "MISSING_AFTER_CLAIMED_SUCCESS")
            (Path(temp) / "promised.json").write_text("old", encoding="utf-8")
            attempt = ws.begin_verification("missing")
            (Path(temp) / "promised.json").unlink()
            deleted = ws.record_verification("missing", exit_code=0, attempt_id=attempt["attempt_id"])
            self.assertEqual(deleted["status"], "INCOMPLETE")
            self.assertEqual(deleted["output_states"]["promised.json"]["state"], "DELETED")
            (Path(temp) / "promised.json").write_text("old", encoding="utf-8")
            attempt = ws.begin_verification("missing")
            (Path(temp) / "promised.json").write_text("new", encoding="utf-8")
            modified = ws.record_verification("missing", exit_code=0, attempt_id=attempt["attempt_id"])
            self.assertEqual(modified["status"], "PASS")
            self.assertEqual(modified["output_states"]["promised.json"]["state"], "MODIFIED")

    def test_legacy_or_reported_result_is_unknown_not_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = self.make_workspace(temp)
            (Path(temp) / "in.txt").write_text("x", encoding="utf-8")
            ws.add_recipe("legacy", command=["old"], inputs=["in.txt"], outputs=["out.txt"])
            mapping = ws.state_dir / "verification_map.json"
            data = json.loads(mapping.read_text(encoding="utf-8"))
            data["runs"].append({"run_id": "OLD", "recipe_id": "legacy", "exit_code": 0, "status": "PASS",
                                 "input_states": {"in.txt": {"exists": True, "sha256": hash_file(Path(temp) / "in.txt"), "size": 1}},
                                 "evidence": [], "observed_at": "old"})
            mapping.write_text(json.dumps(data), encoding="utf-8")
            finding = ws.stale_verifications()[0]
            self.assertEqual(finding["status"], "UNKNOWN")
            self.assertTrue(any(gap["kind"] == "OUTPUT_FINGERPRINT_MISSING" for gap in finding["unverified_gaps"]))

    def test_two_processes_preserve_competing_revision_intents(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            self.accept_revisions(ws, "SPEC", 8)
            (root / "Unicode space").mkdir()
            context = multiprocessing.get_context("spawn")
            barrier = context.Barrier(2)
            queue = context.Queue()
            processes = [context.Process(target=_intent_worker, args=(str(root), revision, barrier, queue)) for revision in (7, 8)]
            for process in processes:
                process.start()
            results = [queue.get(timeout=30) for _ in processes]
            for process in processes:
                process.join(30)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(sum(result["status"] == "ACCEPTED" for result in results), 1)
            self.assertEqual(sum(result["status"] == "REFUSED" for result in results), 1)
            intents = ContinuityLedger(ProjectWorkspace(root)).intents("TASK-ONE")
            self.assertEqual(len(intents), 2)
            self.assertTrue(any("accepted_spec_revision_conflict" in (item["refusal_reason"] or "") for item in intents))

    def test_continue_decisions_are_idempotent_and_session_is_not_a_credential(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            self.accept_revisions(ws, "S", 4)
            ledger = ContinuityLedger(ws)
            expected = hashlib.sha256(b"done").hexdigest()
            accepted = ledger.register_intent(
                "T1", spec_id="S", spec_revision=3, owner="agent", operation_id="OP1",
                targets=["result.txt"], expected_sha256={"result.txt": expected}, session_id="chat-A",
            )
            token = accepted["lease_token"]
            with self.assertRaisesRegex(WorkspaceError, "lease_token"):
                ledger.mark_started("T1", "chat-A")
            ledger.mark_started("T1", token, executor_pid=123)
            self.assertEqual(ledger.continue_task("T1", session_id="chat-B", executor_alive=True)["decision"], "JOIN_ACTIVE_EXECUTOR")
            (root / "result.txt").write_bytes(b"done")
            ledger.record_result("T1", token, exit_code=0, command=["tool"], side_effect_count=1)
            first = ContinuityLedger(ws).continue_task("T1", session_id="new", executor_alive=False)
            second = ContinuityLedger(ws).continue_task("T1", session_id="new", executor_alive=False)
            self.assertEqual(first["decision"], "ACCEPT_COMPLETED_NO_RERUN")
            self.assertEqual(second["decision"], "ACCEPT_COMPLETED_NO_RERUN")
            self.assertEqual(first["side_effect_count"], second["side_effect_count"])
            self.assertEqual(second["side_effect_count"], 1)
            refused = ledger.register_intent("T1", spec_id="S", spec_revision=4, owner="agent-2")
            self.assertEqual(refused["refusal_reason"], "completed_task_requires_explicit_new_task")

            before = ledger.register_intent("T2", spec_id="S", spec_revision=3, owner="agent", operation_id="OP2",
                                            targets=["not-written.txt"])
            ledger.mark_started("T2", before["lease_token"])
            self.assertEqual(ledger.continue_task("T2", executor_alive=False)["decision"], "RESUME_INTERRUPTED")

            unknown = ledger.register_intent("T3", spec_id="S", spec_revision=3, owner="agent", operation_id="OP3",
                                             targets=["effect.txt"], expected_sha256={"effect.txt": expected})
            ledger.mark_started("T3", unknown["lease_token"])
            (root / "effect.txt").write_bytes(b"done")
            self.assertEqual(ledger.continue_task("T3", executor_alive=False)["decision"], "VERIFY_EFFECT")

    def test_corrupt_or_incomplete_journal_blocks_replay_and_preserves_bytes(self):
        for mode in ("corrupt", "missing-digest"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                ws = self.make_workspace(root)
                (root / "a.txt").write_text("a0", encoding="utf-8")
                (root / "b.txt").write_text("b0", encoding="utf-8")
                tx = ws.propose_changes({"a.txt": "a1", "b.txt": "b1"})["transaction_id"]
                ws.validate_transaction(tx)
                with self.assertRaises(RuntimeError):
                    ws.commit_transaction(tx, simulate_crash_after=1)
                journal = ws._tx_folder(tx) / "journal.json"
                if mode == "corrupt":
                    journal.write_bytes(b"{broken")
                else:
                    value = json.loads(journal.read_text(encoding="utf-8"))
                    value.pop("journal_sha256")
                    journal.write_text(json.dumps(value), encoding="utf-8")
                preserved = journal.read_bytes()
                before = ((root / "a.txt").read_bytes(), (root / "b.txt").read_bytes())
                with self.assertRaisesRegex(WorkspaceError, "recovery_blocked_invalid_journal"):
                    ws.recover_transaction(tx)
                self.assertEqual(journal.read_bytes(), preserved)
                self.assertEqual(((root / "a.txt").read_bytes(), (root / "b.txt").read_bytes()), before)
                marker = json.loads((ws._tx_folder(tx) / "recovery-blocked.json").read_text(encoding="utf-8"))
                self.assertEqual(marker["status"], "RECOVERY_BLOCKED")

    def test_two_process_commits_have_one_winner_and_preserve_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            (root / "one target.txt").write_text("base", encoding="utf-8")
            transactions = []
            for value in ("left", "right"):
                tx = ws.propose_changes({"one target.txt": value})["transaction_id"]
                ws.validate_transaction(tx)
                transactions.append(tx)
            context = multiprocessing.get_context("spawn")
            barrier = context.Barrier(2)
            queue = context.Queue()
            processes = [context.Process(target=_commit_worker, args=(str(root), tx, barrier, queue)) for tx in transactions]
            for process in processes:
                process.start()
            results = [queue.get(timeout=30) for _ in processes]
            for process in processes:
                process.join(30)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(sum(result["status"] == "COMMITTED" for result in results), 1)
            self.assertEqual(sum(result["status"] == "REFUSED" for result in results), 1)
            refused_tx = next(result["transaction_id"] for result in results if result["status"] == "REFUSED")
            proposal = json.loads((ws._tx_folder(refused_tx) / "proposal.json").read_text(encoding="utf-8"))
            self.assertEqual(proposal["status"], "CONFLICT_REFUSED")
            self.assertIn("stale_base", proposal["refusal_reason"])

    def test_controlled_write_error_leaves_valid_recoverable_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            (root / "locked.txt").write_text("old", encoding="utf-8")
            tx = ws.propose_changes({"locked.txt": "new"})["transaction_id"]
            ws.validate_transaction(tx)
            with patch.object(ws, "_apply_journal_entry", side_effect=PermissionError("controlled write error")):
                with self.assertRaises(PermissionError):
                    ws.commit_transaction(tx)
            recovered = ws.recover_transaction(tx)
            self.assertEqual(recovered["status"], "COMMITTED")
            self.assertEqual((root / "locked.txt").read_text(encoding="utf-8"), "new")

    def test_real_child_kill_points_resume_without_duplicate_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            self.accept_revisions(ws, "S", 1)
            ledger = ContinuityLedger(ws)
            context = multiprocessing.get_context("spawn")

            before = ledger.register_intent("KILL-BEFORE", spec_id="S", spec_revision=1, owner="child",
                                            operation_id="OP-BEFORE", targets=["before-write.txt"])
            ready = context.Event()
            child = context.Process(target=_before_write_child,
                                    args=(str(root), "KILL-BEFORE", before["lease_token"], ready))
            child.start()
            self.assertTrue(ready.wait(30))
            child.terminate()
            child.join(30)
            self.assertFalse((root / "before-write.txt").exists())
            first = ContinuityLedger(ws).continue_task("KILL-BEFORE", session_id="new", executor_alive=False)
            second = ContinuityLedger(ws).continue_task("KILL-BEFORE", session_id="new", executor_alive=False)
            self.assertEqual((first["decision"], second["decision"]), ("RESUME_INTERRUPTED", "RESUME_INTERRUPTED"))
            self.assertEqual(second["side_effect_count"], 0)

            (root / "left.txt").write_text("L0", encoding="utf-8")
            (root / "right.txt").write_text("R0", encoding="utf-8")
            tx = ws.propose_changes({"left.txt": "L1", "right.txt": "R1"})["transaction_id"]
            ws.validate_transaction(tx)
            ready = context.Event()
            child = context.Process(target=_between_files_child, args=(str(root), tx, ready))
            child.start()
            self.assertTrue(ready.wait(30))
            child.terminate()
            child.join(30)
            journal_path = ws._tx_folder(tx) / "journal.json"
            partial = json.loads(journal_path.read_text(encoding="utf-8"))
            self.assertEqual(partial["journal_sha256"], ws._journal_digest(partial))
            self.assertEqual(sum(bool(entry["applied"]) for entry in partial["entries"]), 1)
            recovered = ProjectWorkspace(root).recover_transaction(tx)
            repeated = ProjectWorkspace(root).recover_transaction(tx)
            self.assertTrue(recovered["recovered"])
            self.assertEqual(repeated["status"], "COMMITTED")
            self.assertEqual(((root / "left.txt").read_text(), (root / "right.txt").read_text()), ("L1", "R1"))

            digest = hashlib.sha256(b"effect-once").hexdigest()
            after = ledger.register_intent("KILL-AFTER", spec_id="S", spec_revision=1, owner="child",
                                           operation_id="OP-AFTER", targets=["after-result.txt"],
                                           expected_sha256={"after-result.txt": digest})
            ready = context.Event()
            child = context.Process(target=_after_result_child,
                                    args=(str(root), "KILL-AFTER", after["lease_token"], ready))
            child.start()
            self.assertTrue(ready.wait(30))
            child.terminate()
            child.join(30)
            output_hash = hash_file(root / "after-result.txt")
            first = ContinuityLedger(ws).continue_task("KILL-AFTER", session_id="new", executor_alive=False)
            second = ContinuityLedger(ws).continue_task("KILL-AFTER", session_id="new", executor_alive=False)
            self.assertEqual(first["decision"], "ACCEPT_COMPLETED_NO_RERUN")
            self.assertEqual(second["decision"], "ACCEPT_COMPLETED_NO_RERUN")
            self.assertEqual(second["side_effect_count"], 1)
            self.assertEqual(hash_file(root / "after-result.txt"), output_hash)

    @unittest.skipUnless(os.name == "nt", "native Windows locked-file semantics")
    def test_windows_locked_target_blocks_commit_then_recovers(self):
        import ctypes
        from ctypes import wintypes

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            target = root / "locked target.txt"
            target.write_text("old", encoding="utf-8")
            tx = ws.propose_changes({"locked target.txt": "new"})["transaction_id"]
            ws.validate_transaction(tx)
            create_file = ctypes.windll.kernel32.CreateFileW
            create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            create_file.restype = wintypes.HANDLE
            handle = create_file(str(target), 0x80000000, 0, None, 3, 0x80, None)
            invalid = ctypes.c_void_p(-1).value
            if handle == invalid:
                self.skipTest("exclusive Windows handle unavailable")
            try:
                with self.assertRaises(OSError):
                    ws.commit_transaction(tx)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
            self.assertEqual(target.read_text(encoding="utf-8"), "old")
            self.assertFalse((ws._tx_folder(tx) / "journal.json").exists())
            self.assertEqual(ws.commit_transaction(tx)["status"], "COMMITTED")
            self.assertEqual(target.read_text(encoding="utf-8"), "new")

    @unittest.skipUnless(os.name == "nt", "Windows path-case acceptance")
    def test_windows_path_case_is_canonicalized(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            self.accept_revisions(ws, "S", 1)
            ledger = ContinuityLedger(ws)
            with self.assertRaisesRegex(WorkspaceError, "casefold"):
                ledger.register_intent("CASE", spec_id="S", spec_revision=1, owner="agent",
                                       targets=["Folder/File.txt", "folder/file.TXT"])

    @unittest.skipUnless(os.name == "nt", "Windows long-path acceptance")
    def test_windows_long_unicode_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = self.make_workspace(root)
            segments = [("довгий каталог " + str(index) + " " + "x" * 35) for index in range(6)]
            relative = Path(*segments) / "результат.json"
            target = root / relative
            try:
                target.parent.mkdir(parents=True)
                target.write_text("ok", encoding="utf-8")
            except OSError as exc:
                self.skipTest(f"Windows long paths unavailable: {exc}")
            self.assertGreater(len(str(target)), 260)
            ws.add_recipe("long-path", command=["verify"], outputs=[str(relative)])
            attempt = ws.begin_verification("long-path")
            run = ws.record_verification("long-path", exit_code=0, attempt_id=attempt["attempt_id"])
            self.assertEqual(run["status"], "PASS")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    unittest.main()
