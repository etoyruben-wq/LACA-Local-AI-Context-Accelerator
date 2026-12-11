"""Append-only, hash-chained records of verified negative experience.

The SQLite triggers protect the application ledger from ordinary UPDATE and
DELETE statements. They are tamper-evident application controls, not protection
from an administrator who can replace the database or its triggers.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _relative_scope(value: str) -> str:
    normalized = value.replace("\\", "/").strip("/")
    parts = normalized.split("/") if normalized else []
    if not normalized or value.startswith(("/", "\\")) or (len(value) > 1 and value[1] == ":") or any(p in {".", ".."} for p in parts):
        raise ValueError(f"scar scope must be a project-relative path: {value!r}")
    return "/".join(parts)


def _clean_text(value: str, max_length: int) -> str:
    value = "".join(char for char in str(value) if char in "\t\n\r" or ord(char) >= 32)
    return re.sub(r"\s+", " ", value).strip()[:max_length]


class ScarStore:
    def __init__(self, db_path: str | Path, anchor_path: str | Path | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.anchor_path = Path(anchor_path) if anchor_path else self.db_path.with_suffix(self.db_path.suffix + ".anchor.json")
        with self._session() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scar_events (
                    sequence INTEGER PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                );
                CREATE TRIGGER IF NOT EXISTS scar_events_no_update
                BEFORE UPDATE ON scar_events BEGIN
                    SELECT RAISE(ABORT, 'scar history is append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS scar_events_no_delete
                BEFORE DELETE ON scar_events BEGIN
                    SELECT RAISE(ABORT, 'scar history is append-only');
                END;
            """)
        if not self.anchor_path.exists():
            self._write_anchor(self.anchor_info())

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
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
    def _anchor_for(count: int, head_hash: str) -> dict[str, Any]:
        return {"schema_version": 1, "event_count": count, "head_hash": head_hash}

    def anchor_info(self) -> dict[str, Any]:
        with self._session() as db:
            row = db.execute("SELECT sequence,event_hash FROM scar_events ORDER BY sequence DESC LIMIT 1").fetchone()
        return self._anchor_for(row["sequence"] if row else 0, row["event_hash"] if row else "GENESIS")

    def _write_anchor(self, value: dict[str, Any]) -> None:
        self.anchor_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            current = json.loads(self.anchor_path.read_text(encoding="utf-8"))
            if int(current.get("event_count", -1)) > int(value["event_count"]):
                return
        except (OSError, ValueError, TypeError):
            pass
        temp = self.anchor_path.with_name(self.anchor_path.name + f".{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
        temp.replace(self.anchor_path)

    def _append(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        event_id = "scar-event:" + uuid.uuid4().hex[:20]
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            if event_type in {"SCAR_RECORDED", "SCAR_DEPRECATED"}:
                states: dict[str, str] = {}
                for row in db.execute("SELECT event_type,payload_json FROM scar_events ORDER BY sequence"):
                    old_payload = json.loads(row["payload_json"])
                    if row["event_type"] == "SCAR_RECORDED":
                        states[old_payload["scar_id"]] = "ACTIVE"
                    elif row["event_type"] == "SCAR_DEPRECATED":
                        states[old_payload["scar_id"]] = "DEPRECATED"
                if event_type == "SCAR_RECORDED" and payload["scar_id"] in states:
                    db.rollback()
                    raise ValueError("scar_id already exists; use a new ID to preserve history")
                if event_type == "SCAR_DEPRECATED" and states.get(payload["scar_id"]) != "ACTIVE":
                    db.rollback()
                    raise ValueError("only an active scar can be deprecated")
            previous = db.execute("SELECT sequence,event_hash FROM scar_events ORDER BY sequence DESC LIMIT 1").fetchone()
            sequence = (previous["sequence"] + 1) if previous else 1
            previous_hash = previous["event_hash"] if previous else "GENESIS"
            body = {"sequence": sequence, "event_id": event_id, "created_at": created_at,
                    "event_type": event_type, "payload": payload, "previous_hash": previous_hash}
            event_hash = hashlib.sha256(_canonical(body)).hexdigest()
            db.execute("INSERT INTO scar_events VALUES(?,?,?,?,?,?,?)",
                       (sequence, event_id, created_at, event_type,
                        json.dumps(payload, ensure_ascii=False, sort_keys=True), previous_hash, event_hash))
            db.commit()
        self._write_anchor(self._anchor_for(sequence, event_hash))
        return {**body, "event_hash": event_hash}

    def add(self, scar_id: str, *, title: str, scopes: Sequence[str], error: str,
            correction: str, evidence: Sequence[str] = (), severity: str = "medium") -> dict[str, Any]:
        scar_id, title, error, correction = (_clean_text(x, 2400) for x in (scar_id, title, error, correction))
        if not all((scar_id, title, error, correction)):
            raise ValueError("scar_id, title, error, and correction are required")
        if len(title) > 240 or len(error) > 2000 or len(correction) > 2000:
            raise ValueError("scar text exceeds its size limit")
        if severity not in {"low", "medium", "high", "critical"}:
            raise ValueError("severity must be low, medium, high, or critical")
        normalized_scopes = sorted({_relative_scope(s) for s in scopes})
        if not normalized_scopes:
            raise ValueError("at least one project-relative scope is required")
        refs = [_clean_text(item, 240) for item in evidence if _clean_text(item, 240)][:20]
        current = self.list_scars(include_deprecated=True)
        if any(item["scar_id"] == scar_id for item in current["scars"]):
            raise ValueError("scar_id already exists; use a new ID to preserve history")
        payload = {"scar_id": scar_id, "title": title, "scopes": normalized_scopes,
                   "error": error, "correction": correction, "evidence": refs, "severity": severity}
        event = self._append("SCAR_RECORDED", payload)
        return {"status": "PASS", "scar": {**payload, "status": "ACTIVE", "event_id": event["event_id"]}}

    def deprecate(self, scar_id: str, reason: str) -> dict[str, Any]:
        reason = _clean_text(reason, 1000)
        if not reason:
            raise ValueError("a deprecation reason is required")
        scars = self.list_scars(include_deprecated=True)["scars"]
        target = next((item for item in scars if item["scar_id"] == scar_id), None)
        if target is None:
            raise ValueError(f"unknown scar_id: {scar_id}")
        if target["status"] != "ACTIVE":
            raise ValueError("only an active scar can be deprecated")
        event = self._append("SCAR_DEPRECATED", {"scar_id": scar_id, "reason": reason[:1000]})
        return {"status": "PASS", "scar_id": scar_id, "new_status": "DEPRECATED", "event_id": event["event_id"]}

    def list_scars(self, *, include_deprecated: bool = False, limit: int = 100) -> dict[str, Any]:
        with self._session() as db:
            rows = db.execute("SELECT * FROM scar_events ORDER BY sequence").fetchall()
        scars: dict[str, dict[str, Any]] = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            if row["event_type"] == "SCAR_RECORDED":
                scars[payload["scar_id"]] = {**payload, "status": "ACTIVE", "created_at": row["created_at"],
                                               "event_id": row["event_id"]}
            elif row["event_type"] == "SCAR_DEPRECATED" and payload["scar_id"] in scars:
                scars[payload["scar_id"]]["status"] = "DEPRECATED"
                scars[payload["scar_id"]]["deprecation_reason"] = payload["reason"]
        values = list(scars.values())
        if not include_deprecated:
            values = [item for item in values if item["status"] == "ACTIVE"]
        values = values[-max(1, min(int(limit), 1000)):]
        return {"status": "PASS", "count": len(values), "scars": values}

    def verify(self, external_anchor: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            with self._session() as db:
                rows = db.execute("SELECT * FROM scar_events ORDER BY sequence").fetchall()
            previous_hash = "GENESIS"
            for expected_sequence, row in enumerate(rows, 1):
                if row["sequence"] != expected_sequence or row["previous_hash"] != previous_hash:
                    return {"status": "TAMPERED", "verified_events": expected_sequence - 1,
                            "failed_sequence": expected_sequence, "reason": "sequence_or_link_mismatch"}
                body = {"sequence": row["sequence"], "event_id": row["event_id"], "created_at": row["created_at"],
                        "event_type": row["event_type"], "payload": json.loads(row["payload_json"]),
                        "previous_hash": row["previous_hash"]}
                calculated = hashlib.sha256(_canonical(body)).hexdigest()
                if calculated != row["event_hash"]:
                    return {"status": "TAMPERED", "verified_events": expected_sequence - 1,
                            "failed_sequence": expected_sequence, "reason": "hash_mismatch"}
                previous_hash = row["event_hash"]
            local_anchor = json.loads(self.anchor_path.read_text(encoding="utf-8"))
            anchors = [("sidecar", local_anchor)]
            if external_anchor is not None:
                anchors.append(("checkpoint", external_anchor))
            for source, anchor in anchors:
                count = anchor.get("event_count")
                expected_hash = anchor.get("head_hash")
                if anchor.get("schema_version", 1) != 1 or not isinstance(count, int) or count < 0 or not isinstance(expected_hash, str):
                    return {"status": "TAMPERED", "verified_events": len(rows), "failed_sequence": None,
                            "reason": "invalid_external_anchor", "anchor_source": source}
                actual_hash = "GENESIS" if count == 0 else (rows[count - 1]["event_hash"] if count <= len(rows) else None)
                if count > len(rows) or actual_hash != expected_hash:
                    return {"status": "TAMPERED", "verified_events": len(rows), "failed_sequence": count,
                            "reason": "anchor_mismatch_or_tail_truncation", "anchor_source": source,
                            "expected_event_count": count, "actual_event_count": len(rows)}
            if len(rows) > int(local_anchor.get("event_count", 0)):
                self._write_anchor(self._anchor_for(len(rows), previous_hash))
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return {"status": "TAMPERED", "verified_events": 0, "failed_sequence": None,
                    "reason": "unreadable_or_malformed_event"}
        return {"status": "PASS", "verified_events": len(rows), "event_count": len(rows), "head_hash": previous_hash,
                "anchor_path": str(self.anchor_path),
                "immutability": "APPLICATION_LEVEL_SQLITE_TRIGGERS"}

    def history(self) -> list[dict[str, Any]]:
        with self._session() as db:
            rows = db.execute("SELECT * FROM scar_events ORDER BY sequence").fetchall()
        return [{"sequence": row["sequence"], "event_id": row["event_id"],
                 "created_at": row["created_at"], "event_type": row["event_type"],
                 "payload": json.loads(row["payload_json"]), "previous_hash": row["previous_hash"],
                 "event_hash": row["event_hash"]} for row in rows]

    def recent_for_scope(self, scopes: Sequence[str], limit: int = 5) -> list[dict[str, Any]]:
        normalized = {_relative_scope(s) for s in scopes if s}
        if not normalized:
            return []
        active = self.list_scars(limit=1000)["scars"]
        matches = [item for item in active if any(
            scar_scope == wanted or scar_scope.startswith(wanted + "/") or wanted.startswith(scar_scope + "/")
            for scar_scope in item["scopes"] for wanted in normalized
        )]
        return matches[-max(0, limit):]
