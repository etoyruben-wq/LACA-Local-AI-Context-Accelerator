import json
import hashlib
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import laca.coordination as coordination_module
from laca.coordination import CoordinationStore


class CoordinationTests(unittest.TestCase):
    TOKENS = {"lead": "lead-0123456789abcdef0123456789abcd", "agent-a": "agent-a-0123456789abcdef0123456789", "agent-b": "agent-b-0123456789abcdef0123456789", "rogue": "rogue-0123456789abcdef0123456789ab"}
    ADMIN = "operator-admin-0123456789abcdef0123456789abcd"

    def setUp(self):
        self._admin_dir = tempfile.TemporaryDirectory()
        self._admin_hash_path = Path(self._admin_dir.name) / "operator-token.sha256"
        self._admin_hash_path.write_text(hashlib.sha256(self.ADMIN.encode()).hexdigest(), encoding="ascii")
        self._admin_hash_path.chmod(0o600)
        self._admin_path_patch = patch.object(coordination_module, "ADMIN_HASH_PATH", self._admin_hash_path)
        self._admin_path_patch.start()

    def tearDown(self):
        self._admin_path_patch.stop()
        self._admin_dir.cleanup()

    def make_store(self, root):
        policy = root / "protected" / "policy.json"
        policy.parent.mkdir()
        policy.write_text(json.dumps({"schema_version": 1, "agents": {
            name: {"authority": level, "token_sha256": hashlib.sha256(token.encode()).hexdigest()}
            for name, level, token in (("lead", 2, self.TOKENS["lead"]), ("agent-a", 1, self.TOKENS["agent-a"]),
                                       ("agent-b", 1, self.TOKENS["agent-b"]), ("rogue", 0, self.TOKENS["rogue"]))
        }}), encoding="utf-8")
        store = CoordinationStore(root / "coord.sqlite", policy)
        store.initialize_policy(self.ADMIN)
        return store, policy

    def register(self, store):
        for name in ("lead", "agent-a", "agent-b"):
            store.register_agent(name, self.TOKENS[name])

    def test_board_roundtrip(self):
        from laca.board import Board
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store,_=self.make_store(root)
            self.register(store)
            board=Board(root)
            board.store=store
            store.create_task("T","report","agent-a",["report"],"lead",self.TOKENS["lead"])
            def act(kind, actor, **kw):
                with patch.dict("os.environ",LACA_AGENT_TOKEN=self.TOKENS[actor],LACA_COORD_ADMIN_TOKEN=self.ADMIN):
                    return board.act(kind,"T",actor,"audit note",**kw)
            act("assign","lead",auditor="agent-b",spec="S@1",outputs=["report"])
            def claim():
                self.assertEqual(store.claim_task("T","agent-a",credential=self.TOKENS["agent-a"])["status"],"PASS")
            claim()
            self.assertEqual(store.complete_task("T","agent-a",self.TOKENS["agent-a"])["status"],"DENIED")
            with self.assertRaises(ValueError): act("submit","agent-a")
            (root/"report").write_text("one")
            act("submit","agent-a")
            with self.assertRaises(PermissionError): act("accept","agent-a")
            (root/"report").write_text("two")
            with self.assertRaises(ValueError): act("accept","agent-b")
            act("return","agent-b")
            claim()
            act("submit","agent-a")
            act("accept","agent-b")
            self.assertEqual(board.view()[0]["status"],"done")
            self.assertEqual([r["kind"] for r in board.view(True)],["assign","submit","return","submit","accept"])

    def test_path_claims_prevent_overlapping_scopes(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _ = self.make_store(Path(temp)); self.register(store)
            store.create_task("A", "work in src", "agent-a", ["src"], "lead", self.TOKENS["lead"])
            store.create_task("B", "work in src/api", "agent-b", ["src/api"], "lead", self.TOKENS["lead"])
            self.assertEqual(store.claim_task("A", "agent-a", credential=self.TOKENS["agent-a"])["status"], "PASS")
            self.assertEqual(store.claim_task("B", "agent-b", credential=self.TOKENS["agent-b"])["status"], "SCOPE_CONFLICT")

    def test_policy_root_controls_authority_and_self_approval_is_denied(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _ = self.make_store(Path(temp)); self.register(store)
            with self.assertRaises(PermissionError):
                store.register_agent("unlisted-agent", "guess")
            with self.assertRaises(PermissionError):
                store.register_agent("lead", self.TOKENS["agent-a"])
            store.propose_decision("d1", "storage", "sqlite", "agent-a", credential=self.TOKENS["agent-a"])
            self.assertEqual(store.approve_decision("d1", "agent-a", self.TOKENS["agent-a"])["status"], "DENIED")
            self.assertEqual(store.approve_decision("d1", "lead", self.TOKENS["lead"])["status"], "PASS")

    def test_policy_missing_fails_closed_even_if_sqlite_has_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); store, policy = self.make_store(root)
            store.register_agent("agent-a", self.TOKENS["agent-a"]); policy.unlink()
            with self.assertRaises(PermissionError):
                store.create_task("T", "work", "agent-a", ["src"], "lead", self.TOKENS["lead"])

    def test_caller_cannot_select_or_modify_the_pinned_policy_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); store, trusted = self.make_store(root); self.register(store)
            malicious = root / "rogue-policy.json"
            malicious.write_text(json.dumps({"schema_version": 1, "agents": {
                "rogue": {"authority": 99, "token_sha256": hashlib.sha256(self.TOKENS["rogue"].encode()).hexdigest()},
                "agent-a": {"authority": 1, "token_sha256": hashlib.sha256(self.TOKENS["agent-a"].encode()).hexdigest()},
            }}), encoding="utf-8")
            alternate = CoordinationStore(root / "coord.sqlite", malicious)
            with self.assertRaises(PermissionError):
                alternate.register_agent("rogue", self.TOKENS["rogue"])
            trusted.write_text(malicious.read_text(encoding="utf-8"), encoding="utf-8")
            with self.assertRaises(PermissionError):
                store.register_agent("rogue", self.TOKENS["rogue"])
            with self.assertRaises(PermissionError):
                store.update_policy("wrong-admin-secret")
            store.update_policy(self.ADMIN)
            self.assertEqual(store.register_agent("rogue", self.TOKENS["rogue"])["authority"], 99)

    def test_task_add_requires_authenticated_creator_with_minimum_authority(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _ = self.make_store(Path(temp)); self.register(store)
            with self.assertRaises(PermissionError):
                store.create_task("T0", "work", "agent-a", ["src"], "rogue", self.TOKENS["rogue"])
            with self.assertRaises(PermissionError):
                store.create_task("T1", "work", "agent-a", ["src"], "lead", "wrong-token")
            result = store.create_task("T2", "work", "agent-a", ["src"], "lead", self.TOKENS["lead"])
            self.assertEqual(result["status"], "PASS")

    def test_uninitialized_ledger_cannot_be_bootstrapped_without_admin_token(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); store, _ = self.make_store(root)
            # make_store initializes it, so use a second path with the same candidate file
            uninitialized = CoordinationStore(root / "new.sqlite", root / "protected" / "policy.json")
            with self.assertRaises(PermissionError):
                uninitialized.register_agent("rogue", self.TOKENS["rogue"])
            with self.assertRaises(PermissionError):
                uninitialized.initialize_policy("attacker-chosen-operator-token")

    def test_decision_conflicts_require_higher_authority_and_supersedes(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _ = self.make_store(Path(temp)); self.register(store)
            store.propose_decision("d1", "storage", "sqlite", "agent-a", 3, credential=self.TOKENS["agent-a"])
            self.assertEqual(store.propose_decision("d2", "storage", "json", "agent-b", 3, credential=self.TOKENS["agent-b"])["status"], "CONFLICT")
            self.assertEqual(store.approve_decision("d1", "agent-a", self.TOKENS["agent-a"])["status"], "DENIED")
            self.assertEqual(store.approve_decision("d1", "lead", self.TOKENS["lead"])["status"], "PASS")

    def test_task_claim_rejects_stale_generation_and_supports_lease_renewal_and_takeover(self):
        with tempfile.TemporaryDirectory() as temp:
            store, _ = self.make_store(Path(temp)); self.register(store)
            store.create_task("T1", "edit source", "agent-a", ["src"], "lead", self.TOKENS["lead"], base_generation=4)
            self.assertEqual(store.claim_task("T1", "agent-a", 5, credential=self.TOKENS["agent-a"])["status"], "STALE_BASE")
            self.assertEqual(store.claim_task("T1", "agent-a", 4, lease_seconds=1, credential=self.TOKENS["agent-a"])["status"], "PASS")
            self.assertEqual(store.renew_task_lease("T1", "agent-a", 1, credential=self.TOKENS["agent-a"])["status"], "PASS")
            with self.assertRaises(TypeError):
                store.claim_task("T1", "agent-b", credential=self.TOKENS["agent-b"], now=time.time() + 1000)
            self.assertEqual(store.claim_task("T1", "agent-b", credential=self.TOKENS["agent-b"])["status"], "DENIED")
            time.sleep(1.05)
            takeover = store.claim_task("T1", "agent-b", credential=self.TOKENS["agent-b"])
            self.assertEqual(takeover["status"], "PASS")
            self.assertTrue(takeover["reclaimed_expired_lease"])
            self.assertEqual(store.complete_task("T1", "agent-a", credential=self.TOKENS["agent-a"])["status"], "DENIED")
            self.assertEqual(store.complete_task("T1", "agent-b", credential=self.TOKENS["agent-b"])["status"], "PASS")

    def test_concurrent_claims_for_overlapping_scopes_have_one_winner(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); store, policy = self.make_store(root); self.register(store)
            store.create_task("A", "task a", "agent-a", ["src"], "lead", self.TOKENS["lead"])
            store.create_task("B", "task b", "agent-b", ["src/api"], "lead", self.TOKENS["lead"])
            barrier = threading.Barrier(2)

            def claim(task_id, agent):
                local = CoordinationStore(root / "coord.sqlite", policy)
                barrier.wait()
                return local.claim_task(task_id, agent, credential=self.TOKENS[agent])["status"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda pair: claim(*pair), [("A", "agent-a"), ("B", "agent-b")]))
            self.assertEqual(results.count("PASS"), 1)
            self.assertEqual(results.count("SCOPE_CONFLICT"), 1)


if __name__ == "__main__":
    unittest.main()
