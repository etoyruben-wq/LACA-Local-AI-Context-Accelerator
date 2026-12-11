"""Durable task/operation recovery decisions for an explicit local workspace.

This ledger never treats a chat/session identifier as authorization.  A random
lease token is required for executor writes; read-only reconciliation is based
on accepted task/spec identity plus observed file fingerprints.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .workspace import WorkspaceError, _file_state, _read_json, _safe_relative, utc_now


class ContinuityLedger:
    def __init__(self, workspace, path: str | Path | None = None):
        self.workspace = workspace
        self.path = Path(path).resolve() if path else workspace.state_dir / "continuity.sqlite"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._session() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA busy_timeout=30000;
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    spec_id TEXT NOT NULL,
                    accepted_revision INTEGER NOT NULL,
                    operation_id TEXT NOT NULL UNIQUE,
                    owner TEXT NOT NULL,
                    lease_hash TEXT NOT NULL,
                    lease_expires REAL NOT NULL,
                    task_state TEXT NOT NULL,
                    operation_state TEXT NOT NULL,
                    effect_state TEXT NOT NULL,
                    session_id TEXT,
                    executor_pid INTEGER,
                    paths_json TEXT NOT NULL,
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS intents (
                    intent_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    spec_id TEXT NOT NULL,
                    requested_revision INTEGER NOT NULL,
                    operation_id TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    refusal_reason TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS execution_records (
                    operation_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    side_effect_count INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT
                );
                CREATE TABLE IF NOT EXISTS audit (
                    event_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        return db

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        db = self._connect()
        try:
            yield db
        except BaseException:
            db.rollback()
            raise
        else:
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _lease_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def _paths(
        self,
        targets: Sequence[str],
        evidence: Sequence[str],
        expected_sha256: Mapping[str, str | None],
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        seen: set[str] = set()
        expected_by_key: dict[str, str | None] = {}
        for path, digest in expected_sha256.items():
            _, rel = _safe_relative(self.workspace.root, path)
            expected_by_key[os.path.normcase(rel)] = digest
        for role, values in (("output", targets), ("evidence", evidence)):
            for value in values:
                target, rel = _safe_relative(self.workspace.root, value)
                key = os.path.normcase(rel)
                if key in seen:
                    raise WorkspaceError(f"duplicate_continuity_path_casefold:{rel}")
                seen.add(key)
                digest_was_declared = key in expected_by_key
                digest = expected_by_key.get(key)
                records.append({
                    "path": rel,
                    "path_key": key,
                    "role": role,
                    "before": _file_state(target),
                    "expected": ({"exists": digest is not None, "sha256": digest}
                                 if digest_was_declared else None),
                })
        return records

    def register_intent(
        self,
        task_id: str,
        *,
        spec_id: str,
        spec_revision: int,
        owner: str,
        operation_id: str | None = None,
        targets: Sequence[str] = (),
        evidence: Sequence[str] = (),
        expected_sha256: Mapping[str, str | None] | None = None,
        session_id: str | None = None,
        lease_seconds: int = 300,
    ) -> dict[str, Any]:
        if not all(isinstance(value, str) and value.strip() for value in (task_id, spec_id, owner)):
            raise WorkspaceError("continuity_task_spec_owner_required")
        if int(spec_revision) < 1 or lease_seconds < 1:
            raise WorkspaceError("invalid_revision_or_lease")
        marker = self.workspace._spec_dir(spec_id) / f"acceptance-rev-{int(spec_revision):04d}.json"
        accepted_spec = _read_json(marker, None)
        if (not accepted_spec or accepted_spec.get("status") != "ACCEPTED"
                or int(accepted_spec.get("revision", 0)) != int(spec_revision)):
            raise WorkspaceError(f"accepted_spec_revision_required:{spec_id}:{spec_revision}")
        operation_id = operation_id or f"OP-{uuid.uuid4().hex[:12]}"
        paths = self._paths(targets, evidence, expected_sha256 or {})
        target_key = hashlib.sha256(self._json(paths).encode("utf-8")).hexdigest()
        intent_id = f"INTENT-{uuid.uuid4().hex[:12]}"
        now = time.time()
        now_text = utc_now()
        lease_token = secrets.token_urlsafe(32)
        result: dict[str, Any]
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            status = "PENDING"
            refusal = None
            if current is None:
                status = "ACCEPTED"
                db.execute("""INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    task_id, spec_id, int(spec_revision), operation_id, owner, self._lease_hash(lease_token),
                    now + lease_seconds, "ACTIVE", "CLAIMED", "NOT_STARTED", session_id, None,
                    self._json(paths), None, now_text, now_text,
                ))
                result = {"status": status, "intent_id": intent_id, "task_id": task_id,
                          "operation_id": operation_id, "lease_token": lease_token,
                          "lease_expires_unix": now + lease_seconds, "accepted_revision": int(spec_revision)}
            elif current["task_state"] == "DONE":
                status = "REFUSED"
                refusal = "completed_task_requires_explicit_new_task"
                result = {"status": status, "intent_id": intent_id, "task_id": task_id,
                          "refusal_reason": refusal, "accepted_revision": current["accepted_revision"]}
            elif int(current["accepted_revision"]) != int(spec_revision):
                status = "REFUSED"
                refusal = f"accepted_spec_revision_conflict:{current['accepted_revision']}"
                result = {"status": status, "intent_id": intent_id, "task_id": task_id,
                          "refusal_reason": refusal, "accepted_revision": current["accepted_revision"]}
            elif current["operation_id"] != operation_id:
                status = "REFUSED"
                refusal = f"active_operation_conflict:{current['operation_id']}"
                result = {"status": status, "intent_id": intent_id, "task_id": task_id,
                          "refusal_reason": refusal, "operation_id": current["operation_id"]}
            elif current["lease_expires"] <= now:
                status = "RECOVERY_LEASE_GRANTED"
                db.execute("UPDATE tasks SET owner=?, lease_hash=?, lease_expires=?, session_id=?, updated_at=? WHERE task_id=?",
                           (owner, self._lease_hash(lease_token), now + lease_seconds, session_id, now_text, task_id))
                result = {"status": status, "intent_id": intent_id, "task_id": task_id,
                          "operation_id": operation_id, "lease_token": lease_token,
                          "lease_expires_unix": now + lease_seconds, "accepted_revision": int(spec_revision)}
            else:
                status = "JOIN_ACTIVE"
                refusal = "existing_unexpired_lease_token_required_for_executor_writes"
                result = {"status": status, "intent_id": intent_id, "task_id": task_id,
                          "operation_id": current["operation_id"], "refusal_reason": refusal,
                          "lease_expires_unix": current["lease_expires"]}
            db.execute("INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?,?)", (
                intent_id, task_id, spec_id, int(spec_revision), operation_id, owner, target_key,
                status, refusal, now_text,
            ))
        return result

    def _authorized_task(self, db: sqlite3.Connection, task_id: str, lease_token: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise WorkspaceError(f"unknown_continuity_task:{task_id}")
        supplied = self._lease_hash(lease_token)
        if not secrets.compare_digest(supplied, row["lease_hash"]):
            raise WorkspaceError("invalid_continuity_lease_token")
        if row["lease_expires"] <= time.time():
            raise WorkspaceError("continuity_lease_expired")
        if row["task_state"] == "DONE":
            raise WorkspaceError("continuity_task_already_done")
        return row

    def mark_started(self, task_id: str, lease_token: str, *, executor_pid: int | None = None) -> dict[str, Any]:
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._authorized_task(db, task_id, lease_token)
            existing = db.execute("SELECT * FROM execution_records WHERE operation_id=?", (row["operation_id"],)).fetchone()
            if existing is None:
                db.execute("INSERT INTO execution_records(operation_id,task_id,started_at) VALUES (?,?,?)",
                           (row["operation_id"], task_id, utc_now()))
            db.execute("UPDATE tasks SET operation_state='EXECUTING', executor_pid=?, updated_at=? WHERE task_id=?",
                       (executor_pid, utc_now(), task_id))
        return {"status": "PASS", "task_id": task_id, "operation_id": row["operation_id"],
                "execution_record_created": existing is None}

    def record_result(
        self,
        task_id: str,
        lease_token: str,
        *,
        exit_code: int,
        command: Sequence[str] = (),
        environment: Mapping[str, Any] | None = None,
        side_effect_count: int = 1,
    ) -> dict[str, Any]:
        if side_effect_count < 0:
            raise WorkspaceError("negative_side_effect_count")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._authorized_task(db, task_id, lease_token)
            paths = json.loads(row["paths_json"])
            for item in paths:
                current = _file_state(self.workspace.root / item["path"])
                if item["expected"] is None and current["exists"]:
                    item["expected"] = current
                item["observed_after"] = current
            result = {"observation_kind": "OBSERVED_EXECUTION", "exit_code": int(exit_code),
                      "command": list(command), "environment": dict(environment or {}),
                      "paths": paths, "recorded_at": utc_now()}
            record = db.execute("SELECT * FROM execution_records WHERE operation_id=?", (row["operation_id"],)).fetchone()
            if record is None:
                raise WorkspaceError("execution_start_record_required")
            first_result = record["result_json"] is None
            if first_result:
                db.execute("UPDATE execution_records SET completed_at=?, side_effect_count=?, result_json=? WHERE operation_id=?",
                           (utc_now(), side_effect_count, self._json(result), row["operation_id"]))
                db.execute("UPDATE tasks SET operation_state='RESULT_WRITTEN', effect_state='OBSERVED', paths_json=?, result_json=?, updated_at=? WHERE task_id=?",
                           (self._json(paths), self._json(result), utc_now(), task_id))
        return {"status": "PASS", "task_id": task_id, "operation_id": row["operation_id"],
                "result_record_created": first_result, "side_effect_count": record["side_effect_count"] if not first_result else side_effect_count}

    def _inspect_paths(self, row: sqlite3.Row) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for item in json.loads(row["paths_json"]):
            current = _file_state(self.workspace.root / item["path"])
            expected = item.get("expected")
            before = item.get("before") or {}
            if expected is not None and current.get("exists") == expected.get("exists") and current.get("sha256") == expected.get("sha256"):
                state = "EXPECTED"
            elif current.get("exists") == before.get("exists") and current.get("sha256") == before.get("sha256"):
                state = "BEFORE"
            elif expected is None:
                state = "UNKNOWN_EXPECTATION"
            else:
                state = "DIVERGED"
            result.append({"path": item["path"], "role": item["role"], "state": state,
                           "before": before, "expected": expected, "current": current})
        return result

    def continue_task(
        self,
        task_id: str,
        *,
        session_id: str | None = None,
        executor_alive: bool | None = None,
    ) -> dict[str, Any]:
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return {"status": "NOT_FOUND", "task_id": task_id, "decision": "EXPLICIT_NEW_TASK_REQUIRED"}
            paths = self._inspect_paths(row)
            visibility = "VISIBLE" if session_id and session_id == row["session_id"] else "UNKNOWN"
            base = {"status": "PASS", "task_id": task_id, "operation_id": row["operation_id"],
                    "task_state": row["task_state"], "operation_state": row["operation_state"],
                    "effect_state": row["effect_state"], "session_visibility": visibility,
                    "accepted_revision": row["accepted_revision"], "owner": row["owner"], "paths": paths,
                    "execution_record_created": False}
            if row["task_state"] == "DONE":
                decision, action = "ACCEPT_COMPLETED_NO_RERUN", "STOP"
            elif executor_alive is True:
                decision, action = "JOIN_ACTIVE_EXECUTOR", "WAIT_OR_JOIN"
            else:
                states = [item["state"] for item in paths]
                all_expected = bool(states) and all(state == "EXPECTED" for state in states)
                all_before = all(state == "BEFORE" for state in states) if states else True
                mixed = "EXPECTED" in states and "BEFORE" in states
                if row["operation_state"] == "RESULT_WRITTEN" and all_expected and row["result_json"] and json.loads(row["result_json"])["exit_code"] == 0:
                    db.execute("UPDATE tasks SET task_state='DONE', operation_state='CONFIRMED', updated_at=? WHERE task_id=?",
                               (utc_now(), task_id))
                    decision, action = "ACCEPT_COMPLETED_NO_RERUN", "STOP"
                    base["task_state"] = "DONE"
                    base["operation_state"] = "CONFIRMED"
                elif mixed:
                    decision, action = "RECOVER_PARTIAL_COMMIT", "VALIDATE_JOURNAL_THEN_ROLL_FORWARD"
                elif all_before and row["effect_state"] == "NOT_STARTED":
                    decision, action = "RESUME_INTERRUPTED", "REACQUIRE_LEASE_THEN_EXECUTE_ONCE"
                elif all_expected:
                    decision, action = "VERIFY_EFFECT", "CONFIRM_RESULT_EVIDENCE_BEFORE_ACCEPTING"
                else:
                    decision, action = "BLOCK_REPEAT_EFFECT_UNKNOWN", "POINT_CHECK_OR_FORENSIC_RECOVERY"
            record = db.execute("SELECT side_effect_count FROM execution_records WHERE operation_id=?",
                                (row["operation_id"],)).fetchone()
            base.update({"decision": decision, "action": action,
                         "side_effect_count": int(record["side_effect_count"]) if record else 0})
            event_detail = {"decision": decision, "action": action, "session_visibility": visibility,
                            "executor_alive": executor_alive}
            last = db.execute("SELECT detail_json FROM audit WHERE task_id=? AND kind='CONTINUE_DECISION' ORDER BY rowid DESC LIMIT 1",
                              (task_id,)).fetchone()
            if not last or last["detail_json"] != self._json(event_detail):
                db.execute("INSERT INTO audit VALUES (?,?,?,?,?)",
                           (f"AUD-{uuid.uuid4().hex[:12]}", task_id, "CONTINUE_DECISION", self._json(event_detail), utc_now()))
            return base

    def who(self) -> dict[str, Any]:
        now = time.time()
        with self._session() as db:
            rows = db.execute("SELECT task_id,spec_id,accepted_revision,operation_id,owner,lease_expires,task_state,operation_state,effect_state,session_id FROM tasks ORDER BY task_id").fetchall()
        tasks = []
        for row in rows:
            item = dict(row)
            item["lease_state"] = "ACTIVE" if row["lease_expires"] > now and row["task_state"] != "DONE" else "EXPIRED_OR_CLOSED"
            tasks.append(item)
        return {"status": "PASS", "tasks": tasks}

    def intents(self, task_id: str | None = None) -> list[dict[str, Any]]:
        with self._session() as db:
            if task_id is None:
                rows = db.execute("SELECT * FROM intents ORDER BY created_at,intent_id").fetchall()
            else:
                rows = db.execute("SELECT * FROM intents WHERE task_id=? ORDER BY created_at,intent_id", (task_id,)).fetchall()
        return [dict(row) for row in rows]
