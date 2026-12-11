"""Shared local task and decision ledger for independent agent sessions.

Authority is read from an operator-managed Policy Root JSON file. The file must
be protected by OS permissions from the agent processes for this to be a real
trust boundary; the SQLite ledger is never an authority source.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import hashlib
import hmac
import os
import sqlite3
import time
from pathlib import Path
import stat
from typing import Any, Iterator

ADMIN_HASH_PATH = Path.home() / ".config" / "laca" / "coord_admin_token.sha256"


def _scope(path: str) -> str:
    raw = path.replace("\\", "/")
    if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise ValueError(f"scope must be project-relative: {path!r}")
    value = raw.strip("/")
    if not value or value == "." or any(part == ".." for part in value.split("/")):
        raise ValueError(f"scope must be a project-relative path: {path!r}")
    return value.casefold()


def _overlaps(left: list[str], right: list[str]) -> bool:
    return any(a == b or a.startswith(b + "/") or b.startswith(a + "/") for a in left for b in right)


class CoordinationStore:
    def __init__(self, path: str | Path, policy_root: str | Path | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        configured = policy_root or os.environ.get("LACA_POLICY_ROOT")
        self.policy_root = Path(configured).expanduser().resolve() if configured else None
        with self._session() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS agents (
                    agent_id TEXT PRIMARY KEY, authority INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, title TEXT NOT NULL,
                    assignee TEXT NOT NULL REFERENCES agents(agent_id),
                    status TEXT NOT NULL, scopes_json TEXT NOT NULL,
                    base_generation INTEGER NOT NULL, created_at REAL NOT NULL,
                    updated_at REAL NOT NULL, lease_expires_at REAL
                );
                CREATE TABLE IF NOT EXISTS board_cards (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id), conductor TEXT, auditor TEXT,
                    spec TEXT, outputs TEXT);
                CREATE TABLE IF NOT EXISTS board_events (
                    seq INTEGER PRIMARY KEY, task_id TEXT REFERENCES board_cards(task_id),
                    at REAL, actor TEXT, kind TEXT, detail TEXT, files TEXT);
                CREATE TABLE IF NOT EXISTS decisions (
                    decision_id TEXT PRIMARY KEY, decision_key TEXT NOT NULL,
                    value TEXT NOT NULL, proposer TEXT NOT NULL REFERENCES agents(agent_id),
                    status TEXT NOT NULL, base_generation INTEGER NOT NULL,
                    created_at REAL NOT NULL, resolved_by TEXT REFERENCES agents(agent_id),
                    supersedes TEXT
                );
                CREATE INDEX IF NOT EXISTS decisions_key_status ON decisions(decision_key, status);
                CREATE TABLE IF NOT EXISTS policy_pins (
                    version INTEGER PRIMARY KEY, policy_path TEXT NOT NULL,
                    policy_sha256 TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS policy_pins_no_update
                BEFORE UPDATE ON policy_pins BEGIN SELECT RAISE(ABORT, 'policy pin history is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS policy_pins_no_delete
                BEFORE DELETE ON policy_pins BEGIN SELECT RAISE(ABORT, 'policy pin history is append-only'); END;
            """)
            columns = {r["name"] for r in db.execute("PRAGMA table_info(tasks)")}
            if "lease_expires_at" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN lease_expires_at REAL")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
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

    def _verify_admin(self, credential: str | None) -> None:
        try:
            metadata = ADMIN_HASH_PATH.stat()
            if os.name != "nt" and (metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or metadata.st_uid != os.geteuid()):
                raise PermissionError("operator-token hash file must be private and owned by this account")
            expected_hash = ADMIN_HASH_PATH.read_text(encoding="ascii").strip().lower()
        except OSError as exc:
            raise PermissionError(f"operator-token hash is unavailable: {ADMIN_HASH_PATH}") from exc
        supplied_hash = hashlib.sha256(credential.encode("utf-8")).hexdigest() if credential else ""
        if len(expected_hash) != 64 or not credential or len(credential) < 32 or not hmac.compare_digest(expected_hash, supplied_hash):
            raise PermissionError("operator credential is missing or invalid")

    @staticmethod
    def _read_policy(path: Path) -> tuple[dict[str, dict[str, Any]], str]:
        try:
            data = path.read_bytes()
            raw = json.loads(data.decode("utf-8"))
            agents = raw["agents"]
            if raw.get("schema_version") != 1 or not isinstance(agents, dict):
                raise ValueError
            result = {}
            for agent, entry in agents.items():
                level = entry.get("authority") if isinstance(entry, dict) else None
                token_hash = entry.get("token_sha256") if isinstance(entry, dict) else None
                if (not isinstance(agent, str) or not isinstance(level, int) or level < 0
                        or not isinstance(token_hash, str) or len(token_hash) != 64):
                    raise ValueError
                result[agent] = {"authority": level, "token_sha256": token_hash.lower(), "board_conductor": entry.get("board_conductor") is True}
            if not result:
                raise ValueError
            return result, hashlib.sha256(data).hexdigest()
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise PermissionError(f"Policy Root missing or invalid: {path}") from exc

    def _latest_policy_pin(self) -> sqlite3.Row | None:
        with self._session() as db:
            return db.execute("SELECT * FROM policy_pins ORDER BY version DESC LIMIT 1").fetchone()

    def initialize_policy(self, admin_credential: str | None) -> dict[str, Any]:
        """Bind a new ledger to its operator-approved Policy Root exactly once."""
        self._verify_admin(admin_credential)
        if self.policy_root is None:
            raise ValueError("policy_root is required for policy initialization")
        _, digest = self._read_policy(self.policy_root)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM policy_pins LIMIT 1").fetchone():
                raise ValueError("Policy Root is already pinned; use the operator policy-update procedure")
            db.execute("INSERT INTO policy_pins VALUES (1, ?, ?, ?)",
                       (str(self.policy_root), digest, time.time()))
        return {"status": "PASS", "policy_path": str(self.policy_root), "policy_sha256": digest, "version": 1}

    def update_policy(self, admin_credential: str | None) -> dict[str, Any]:
        """Append an operator-authorized policy pin; ordinary agent calls cannot rotate it."""
        self._verify_admin(admin_credential)
        if self.policy_root is None:
            raise ValueError("policy_root is required for policy update")
        _, digest = self._read_policy(self.policy_root)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("SELECT version FROM policy_pins ORDER BY version DESC LIMIT 1").fetchone()
            if latest is None:
                raise ValueError("Policy Root is not initialized; use policy-init first")
            version = int(latest["version"]) + 1
            db.execute("INSERT INTO policy_pins VALUES (?, ?, ?, ?)",
                       (version, str(self.policy_root), digest, time.time()))
        return {"status": "PASS", "policy_path": str(self.policy_root), "policy_sha256": digest, "version": version}

    def _policy(self) -> dict[str, dict[str, Any]]:
        pin = self._latest_policy_pin()
        if pin is None:
            raise PermissionError("Policy Root is not operator-pinned; run coord policy-init")
        pinned_path = Path(pin["policy_path"]).resolve()
        if self.policy_root is not None and self.policy_root != pinned_path:
            raise PermissionError("caller-selected Policy Root does not match the ledger's operator pin")
        policy, digest = self._read_policy(pinned_path)
        if not hmac.compare_digest(digest, pin["policy_sha256"]):
            raise PermissionError("Policy Root changed since operator approval; run coord policy-update")
        return policy

    def _authorized(self, agent_id: str, credential: str | None) -> int:
        entry = self._policy().get(agent_id)
        if entry is None:
            raise PermissionError(f"agent is not authorized by Policy Root: {agent_id}")
        if not credential or len(credential) < 32 or not hmac.compare_digest(hashlib.sha256(credential.encode("utf-8")).hexdigest(), entry["token_sha256"]):
            raise PermissionError(f"agent credential is missing or invalid: {agent_id}")
        return entry["authority"]

    def register_agent(self, agent_id: str, credential: str | None = None) -> dict[str, Any]:
        agent_id = agent_id.strip()
        if not agent_id:
            raise ValueError("agent_id must be non-empty")
        authority = self._authorized(agent_id, credential)
        with self._session() as db:
            db.execute("INSERT INTO agents VALUES (?, ?, ?) ON CONFLICT(agent_id) DO UPDATE SET authority=excluded.authority",
                       (agent_id, authority, time.time()))
        return {"status": "PASS", "agent_id": agent_id, "authority": authority}

    def create_task(self, task_id: str, title: str, assignee: str,
                    scopes: list[str], creator: str, credential: str | None,
                    base_generation: int = 0) -> dict[str, Any]:
        normalized = sorted({_scope(s) for s in scopes})
        if not task_id.strip() or not title.strip() or not normalized:
            raise ValueError("task_id, title, and at least one path scope are required")
        policy = self._policy()
        creator_authority = self._authorized(creator, credential)
        if creator_authority < 1:
            raise PermissionError("task creation requires authority level 1 or higher")
        if assignee not in policy:
            raise PermissionError(f"assignee is not authorized by Policy Root: {assignee}")
        with self._session() as db:
            if not db.execute("SELECT 1 FROM agents WHERE agent_id=?", (assignee,)).fetchone():
                raise ValueError(f"unregistered agent: {assignee}")
            now = time.time()
            db.execute("INSERT INTO tasks(task_id,title,assignee,status,scopes_json,base_generation,created_at,updated_at,lease_expires_at) VALUES (?, ?, ?, 'assigned', ?, ?, ?, ?, NULL)",
                       (task_id, title, assignee, json.dumps(normalized), base_generation, now, now))
        return {"status": "PASS", "task_id": task_id, "assignee": assignee, "created_by": creator, "scopes": normalized}

    def claim_task(self, task_id: str, agent_id: str, current_generation: int | None = None,
                   lease_seconds: int = 300, credential: str | None = None) -> dict[str, Any]:
        self._authorized(agent_id, credential)
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        now = time.time()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            task = db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if not task:
                return {"status": "NOT_FOUND", "task_id": task_id}
            expired = task["status"] == "in_progress" and task["lease_expires_at"] is not None and task["lease_expires_at"] <= now
            card = db.execute("SELECT auditor FROM board_cards WHERE task_id=?", (task_id,)).fetchone()
            if card and task["assignee"] != agent_id:
                return {"status": "DENIED", "reason": "board assignment reserved"}
            if task["assignee"] != agent_id and not expired:
                return {"status": "DENIED", "reason": "task assigned to another agent", "assignee": task["assignee"]}
            if task["status"] != "assigned" and not expired:
                return {"status": "DENIED", "reason": "task has an active lease", "lease_expires_at": task["lease_expires_at"]}
            if current_generation is not None and task["base_generation"] != current_generation:
                return {"status": "STALE_BASE", "base_generation": task["base_generation"],
                        "current_generation": current_generation, "reason": "reassign against the current checkpoint"}
            mine = json.loads(task["scopes_json"])
            active = db.execute("SELECT task_id, scopes_json FROM tasks WHERE status='in_progress' AND lease_expires_at>? AND task_id<>?", (now, task_id)).fetchall()
            conflicts = [row["task_id"] for row in active if _overlaps(mine, json.loads(row["scopes_json"]))]
            if conflicts:
                return {"status": "SCOPE_CONFLICT", "conflicting_tasks": conflicts, "scopes": mine}
            expires = now + lease_seconds
            db.execute("UPDATE tasks SET assignee=?, status='in_progress', updated_at=?, lease_expires_at=? WHERE task_id=?",
                       (agent_id, now, expires, task_id))
        return {"status": "PASS", "task_id": task_id, "scopes": mine,
                "base_generation": task["base_generation"], "lease_expires_at": expires,
                "reclaimed_expired_lease": bool(expired)}

    def renew_task_lease(self, task_id: str, agent_id: str, lease_seconds: int = 300,
                         credential: str | None = None) -> dict[str, Any]:
        self._authorized(agent_id, credential)
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        now = time.time()
        expires = now + lease_seconds
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("UPDATE tasks SET updated_at=?, lease_expires_at=? WHERE task_id=? AND assignee=? AND status='in_progress' AND lease_expires_at>?",
                             (now, expires, task_id, agent_id, now))
            if not cur.rowcount:
                return {"status": "DENIED", "reason": "no active unexpired lease for this agent"}
        return {"status": "PASS", "task_id": task_id, "lease_expires_at": expires}

    def complete_task(self, task_id: str, agent_id: str, credential: str | None = None) -> dict[str, Any]:
        self._authorized(agent_id, credential)
        now = time.time()
        with self._session() as db:
            cur = db.execute("UPDATE tasks SET status='done', updated_at=?, lease_expires_at=NULL WHERE task_id=? AND assignee=? AND status='in_progress' AND lease_expires_at>? AND task_id NOT IN (SELECT task_id FROM board_cards)",
                             (now, task_id, agent_id, now))
            if not cur.rowcount:
                return {"status": "DENIED", "reason": "only the active assignee with an unexpired lease can complete this task"}
        return {"status": "PASS", "task_id": task_id, "status_value": "done"}

    def propose_decision(self, decision_id: str, key: str, value: str,
                         proposer: str, base_generation: int = 0,
                         supersedes: str | None = None,
                         credential: str | None = None) -> dict[str, Any]:
        if not decision_id.strip() or not key.strip() or not value.strip():
            raise ValueError("decision_id, key, and value are required")
        self._authorized(proposer, credential)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM agents WHERE agent_id=?", (proposer,)).fetchone():
                raise ValueError(f"unregistered agent: {proposer}")
            prior = db.execute("SELECT decision_id, value, status FROM decisions WHERE decision_key=? AND status IN ('proposed','approved')", (key,)).fetchall()
            conflict_ids = [row["decision_id"] for row in prior if row["value"] != value]
            conflict = bool(conflict_ids)
            status = "proposed" if not conflict or supersedes in conflict_ids else "conflict"
            if conflict and status == "conflict":
                db.execute("UPDATE decisions SET status='conflict' WHERE decision_key=? AND status='proposed'", (key,))
            db.execute("INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                       (decision_id, key, value, proposer, status, base_generation, time.time(), supersedes))
        return {"status": status.upper(), "decision_id": decision_id, "conflicts_with": conflict_ids}

    def approve_decision(self, decision_id: str, approver: str, credential: str | None = None) -> dict[str, Any]:
        policy = self._policy()
        actor = policy.get(approver)
        if actor is None:
            return {"status": "DENIED", "reason": "approver is not authorized by Policy Root"}
        try:
            actor_authority = self._authorized(approver, credential)
        except PermissionError:
            return {"status": "DENIED", "reason": "approver credential is missing or invalid"}
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            decision = db.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
            if not decision:
                return {"status": "NOT_FOUND", "decision_id": decision_id}
            if approver == decision["proposer"]:
                return {"status": "DENIED", "reason": "proposer cannot approve their own decision"}
            proposer = policy.get(decision["proposer"])
            proposer_authority = proposer["authority"] if proposer else None
            if proposer_authority is None or actor_authority < proposer_authority:
                return {"status": "DENIED", "reason": "approver lacks the required Policy Root authority"}
            if decision["status"] == "approved":
                return {"status": "PASS", "decision_id": decision_id, "already_approved": True}
            if decision["status"] == "conflict":
                competitors = db.execute("SELECT proposer FROM decisions WHERE decision_key=? AND status='conflict'", (decision["decision_key"],)).fetchall()
                required = max((policy.get(r["proposer"], {"authority": 10**9})["authority"] for r in competitors), default=0)
                if actor_authority <= required:
                    return {"status": "DENIED", "reason": "conflict resolution requires authority above every conflicting proposer"}
                db.execute("UPDATE decisions SET status='superseded', resolved_by=? WHERE decision_key=? AND status='conflict' AND decision_id<>?",
                           (approver, decision["decision_key"], decision_id))
            conflicts = db.execute("SELECT decision_id, value FROM decisions WHERE decision_key=? AND status='approved'", (decision["decision_key"],)).fetchall()
            divergent = [r["decision_id"] for r in conflicts if r["value"] != decision["value"]]
            if divergent and decision["supersedes"] not in divergent:
                return {"status": "CONFLICT", "conflicts_with": divergent, "reason": "explicit supersedes id required"}
            if decision["supersedes"]:
                target = db.execute("SELECT decision_key, status FROM decisions WHERE decision_id=?", (decision["supersedes"],)).fetchone()
                if target and target["decision_key"] == decision["decision_key"] and target["status"] in {"conflict", "proposed", "approved"}:
                    db.execute("UPDATE decisions SET status='superseded', resolved_by=? WHERE decision_id=?", (approver, decision["supersedes"]))
            db.execute("UPDATE decisions SET status='approved', resolved_by=? WHERE decision_id=?", (approver, decision_id))
        return {"status": "PASS", "decision_id": decision_id, "approved_by": approver}

    def list_items(self) -> dict[str, Any]:
        with self._session() as db:
            agents = [dict(r) for r in db.execute("SELECT agent_id, authority FROM agents ORDER BY authority DESC, agent_id")]
            tasks = [dict(r) for r in db.execute("SELECT task_id, title, assignee, status, scopes_json, base_generation, lease_expires_at FROM tasks ORDER BY created_at")]
            decisions = [dict(r) for r in db.execute("SELECT decision_id, decision_key, value, proposer, status, base_generation, resolved_by, supersedes FROM decisions ORDER BY created_at")]
        for task in tasks:
            task["scopes"] = json.loads(task.pop("scopes_json"))
        return {"status": "PASS", "agents": agents, "tasks": tasks, "decisions": decisions}
