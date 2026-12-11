"""Deterministic, zero-float, zero-LLM cost and loop control for coding agents.

Implements three integer-only mechanisms stored in AI_STATE/economizer.sqlite:
1. Micro-Skills Ledger: records FAIL -> OK command transitions across distinct
   sessions; promotes at k=3 sessions to ACTIVE, and degrades ACTIVE -> WEAKENED
   -> QUARANTINED on subsequent canonical command failures without deleting history.
2. Tool Bitmask & Idle Pruning: deterministic slot bitmask (1 << slot) per task
   profile plus integer idle counters (prunes unpinned tools after 0 invocations
   across >=10 prompts in >=2 sessions, or >=5 consecutive unused sessions).
3. SHA-256 Loop Guard: normalizes volatile stderr noise (PIDs, hex addresses,
   timestamps, line numbers) and hashes (scope | exit_code | normalized_stderr);
   1st failure -> ALLOW, 2nd identical consecutive hash -> REDIRECT, 3rd+ -> HALT.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

SCHEMA_VERSION = 1

SKILL_CANDIDATE = "CANDIDATE"
SKILL_ACTIVE = "ACTIVE"
SKILL_WEAKENED = "WEAKENED"
SKILL_QUARANTINED = "QUARANTINED"
SKILL_STALE = "STALE"
VALID_SKILL_STATES = {SKILL_CANDIDATE, SKILL_ACTIVE, SKILL_WEAKENED, SKILL_QUARANTINED, SKILL_STALE}

MSKILL_TTL_DAYS_DEFAULT = 30
MSKILL_DAY_MS = 86_400_000

LOOP_ALLOW = "ALLOW"
LOOP_REDIRECT = "REDIRECT"
LOOP_HALT = "HALT"

TOOL_CATEGORIES = (
    "core_fs",
    "native_build",
    "hdl_sim",
    "test_runner",
    "vcs",
    "web_mcp",
    "browser_ui",
    "custom",
)

PROFILE_ALLOWED_CATEGORIES: dict[str, set[str]] = {
    "c11_build": {"core_fs", "native_build", "test_runner", "vcs"},
    "rtl_fpga": {"core_fs", "hdl_sim", "native_build", "test_runner", "vcs"},
    "python_test": {"core_fs", "test_runner", "vcs"},
    "docs_audit": {"core_fs", "vcs"},
    "full": set(TOOL_CATEGORIES),
}

HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]{4,16}")
ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?")
PID_RE = re.compile(r"(?i)\b(?:pid|process|tid)[=:\s]+\d+\b")
TMP_NUM_RE = re.compile(r"(?i)(?:tmp|temp)[a-z0-9_-]*\d+")


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _clean_token(value: str, limit: int = 240) -> str:
    cleaned = " ".join(str(value or "").split()).strip()
    return cleaned[:limit]


def normalize_stderr(stderr_text: str) -> str:
    """Strip volatile runtime tokens while keeping deterministic compiler/test diagnostics."""
    text = str(stderr_text or "").strip()
    if not text:
        return ""
    text = ISO_TS_RE.sub("<ts>", text)
    text = HEX_ADDR_RE.sub("<hex>", text)
    text = PID_RE.sub("pid=<id>", text)
    text = TMP_NUM_RE.sub("<tmp>", text)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    return "\n".join(lines[:40])[:4000]


def compute_error_signature(scope: str, exit_code: int, stderr_text: str) -> str:
    norm_scope = _clean_token(scope or "project", 160).casefold()
    norm_err = normalize_stderr(stderr_text)
    payload = f"{norm_scope}|{int(exit_code)}|{norm_err}".encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()


def _estimate_tokens_int(char_count: int) -> int:
    if char_count <= 0:
        return 0
    return (int(char_count) + 3) // 4


class TokenEconomizer:
    """Zero-float deterministic economizer backed by SQLite."""

    def __init__(
        self,
        root: str | Path,
        db_path: str | Path | None = None,
        *,
        promotion_sessions: int = 3,
        idle_prompts_threshold: int = 10,
        idle_min_sessions: int = 2,
        idle_consecutive_sessions: int = 5,
    ):
        if promotion_sessions < 1:
            raise ValueError("promotion_sessions must be >= 1")
        self.root = Path(root).resolve()
        if db_path is not None:
            self.db_path = Path(db_path).resolve()
        else:
            self.db_path = self.root.joinpath("AI_STATE", "economizer.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.promotion_sessions = int(promotion_sessions)
        self.idle_prompts_threshold = int(idle_prompts_threshold)
        self.idle_min_sessions = int(idle_min_sessions)
        self.idle_consecutive_sessions = int(idle_consecutive_sessions)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA busy_timeout=15000")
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

    def _init_db(self) -> None:
        with self._session() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS econ_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_failures (
                    session_id TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    failed_command TEXT NOT NULL,
                    error_hash TEXT NOT NULL,
                    exit_code INTEGER NOT NULL,
                    observed_at TEXT NOT NULL,
                    PRIMARY KEY (session_id, scope)
                );
                CREATE TABLE IF NOT EXISTS micro_skills (
                    skill_key TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    failed_command TEXT NOT NULL,
                    canonical_command TEXT NOT NULL,
                    confirm_count INTEGER NOT NULL DEFAULT 0,
                    fail_streak INTEGER NOT NULL DEFAULT 0,
                    authority_state TEXT NOT NULL DEFAULT 'CANDIDATE',
                    sessions_json TEXT NOT NULL DEFAULT '[]',
                    ttl_days INTEGER NOT NULL DEFAULT 30,
                    activated_at_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS micro_skill_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    skill_key TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    event_kind TEXT NOT NULL,
                    previous_state TEXT NOT NULL,
                    new_state TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tool_registry (
                    tool_name TEXT PRIMARY KEY,
                    slot INTEGER NOT NULL UNIQUE,
                    category TEXT NOT NULL,
                    schema_chars INTEGER NOT NULL DEFAULT 400,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    idle_prompts INTEGER NOT NULL DEFAULT 0,
                    idle_sessions_json TEXT NOT NULL DEFAULT '[]',
                    consecutive_unused_sessions INTEGER NOT NULL DEFAULT 0,
                    total_calls INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS loop_streaks (
                    scope TEXT PRIMARY KEY,
                    last_error_hash TEXT NOT NULL,
                    streak_count INTEGER NOT NULL DEFAULT 0,
                    last_command TEXT NOT NULL,
                    last_exit_code INTEGER NOT NULL,
                    action TEXT NOT NULL DEFAULT 'ALLOW',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ssd_acceptance_loop (
                    contract_id TEXT NOT NULL,
                    acceptance_idx INTEGER NOT NULL,
                    scope TEXT NOT NULL,
                    streak INTEGER NOT NULL DEFAULT 0,
                    last_evidence TEXT,
                    last_ts_ms INTEGER,
                    PRIMARY KEY (contract_id, acceptance_idx)
                );
                """
            )
            db.execute(
                "INSERT OR IGNORE INTO econ_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            cols = {row["name"] for row in db.execute("PRAGMA table_info(micro_skills)").fetchall()}
            if "ttl_days" not in cols:
                db.execute("ALTER TABLE micro_skills ADD COLUMN ttl_days INTEGER NOT NULL DEFAULT 30")
            if "activated_at_ms" not in cols:
                db.execute("ALTER TABLE micro_skills ADD COLUMN activated_at_ms INTEGER NOT NULL DEFAULT 0")
                db.execute(
                    "UPDATE micro_skills SET activated_at_ms=? WHERE authority_state IN ('ACTIVE','WEAKENED') AND activated_at_ms=0",
                    (_now_ms(),),
                )

    @staticmethod
    def _normalize_command(command: Sequence[str] | str) -> str:
        if isinstance(command, str):
            raw = command
        else:
            raw = " ".join(str(part) for part in command)
        return _clean_token(raw, 320)

    @staticmethod
    def _skill_key(scope: str, failed_cmd: str, canonical_cmd: str) -> str:
        raw = f"{scope.casefold()}|{failed_cmd}|{canonical_cmd}".encode("utf-8")
        return "mskill:" + hashlib.sha256(raw).hexdigest()[:20]

    def record_execution(
        self,
        *,
        session_id: str,
        scope: str = "project",
        command: Sequence[str] | str,
        exit_code: int,
        stderr_text: str = "",
        stderr_sha256: str | None = None,
        tool_name: str = "",
    ) -> dict[str, Any]:
        """Record one observed command outcome, updating Loop Guard, Micro-Skills, and Tool usage."""
        clean_session = _clean_token(session_id or "default", 120)
        clean_scope = _clean_token(scope or "project", 160)
        norm_cmd = self._normalize_command(command)
        if not norm_cmd:
            raise ValueError("command must be non-empty")
        code = int(exit_code)
        now = _utc_now()

        if stderr_text:
            err_sig = compute_error_signature(clean_scope, code, stderr_text)
        elif stderr_sha256:
            payload = f"{clean_scope.casefold()}|{code}|{stderr_sha256}".encode("utf-8")
            err_sig = hashlib.sha256(payload).hexdigest()
        else:
            err_sig = compute_error_signature(clean_scope, code, f"exit={code}|cmd={norm_cmd}")

        skill_update: dict[str, Any] | None = None
        loop_report: dict[str, Any]

        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")

            if tool_name:
                tname = _clean_token(tool_name, 120)
                db.execute(
                    """
                    UPDATE tool_registry
                    SET idle_prompts=0,
                        idle_sessions_json='[]',
                        consecutive_unused_sessions=0,
                        total_calls=total_calls + 1,
                        updated_at=?
                    WHERE tool_name=?
                    """,
                    (now, tname),
                )

            if code == 0:
                db.execute("DELETE FROM loop_streaks WHERE scope=?", (clean_scope,))
                loop_report = {
                    "scope": clean_scope,
                    "action": LOOP_ALLOW,
                    "streak_count": 0,
                    "error_signature": None,
                    "directive": None,
                }

                # Check if this canonical command already exists and succeeded (restores WEAKENED -> ACTIVE)
                existing_active = db.execute(
                    """
                    SELECT * FROM micro_skills
                    WHERE scope=? AND canonical_command=?
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (clean_scope, norm_cmd),
                ).fetchone()
                now_ms = _now_ms()
                if existing_active and existing_active["authority_state"] == SKILL_WEAKENED:
                    db.execute(
                        """
                        UPDATE micro_skills
                        SET authority_state=?, fail_streak=0, activated_at_ms=?, updated_at=?
                        WHERE skill_key=?
                        """,
                        (SKILL_ACTIVE, now_ms, now, existing_active["skill_key"]),
                    )
                    db.execute(
                        """
                        INSERT INTO micro_skill_events(skill_key,session_id,event_kind,previous_state,new_state,detail,created_at)
                        VALUES(?,?,?,?,?,?,?)
                        """,
                        (
                            existing_active["skill_key"],
                            clean_session,
                            "RECOVERED_ON_PASS",
                            SKILL_WEAKENED,
                            SKILL_ACTIVE,
                            f"canonical command passed: {norm_cmd}",
                            now,
                        ),
                    )
                    skill_update = {
                        "skill_key": existing_active["skill_key"],
                        "authority_state": SKILL_ACTIVE,
                        "transition": "WEAKENED->ACTIVE",
                    }

                pending = db.execute(
                    "SELECT * FROM pending_failures WHERE session_id=? AND scope=?",
                    (clean_session, clean_scope),
                ).fetchone()
                if pending and pending["failed_command"] != norm_cmd:
                    failed_cmd = pending["failed_command"]
                    skey = self._skill_key(clean_scope, failed_cmd, norm_cmd)
                    row = db.execute(
                        "SELECT * FROM micro_skills WHERE skill_key=?",
                        (skey,),
                    ).fetchone()
                    if row is None:
                        sessions = [clean_session]
                        count = 1
                        new_state = SKILL_ACTIVE if count >= self.promotion_sessions else SKILL_CANDIDATE
                        act_ms = now_ms if new_state == SKILL_ACTIVE else 0
                        db.execute(
                            """
                            INSERT INTO micro_skills(
                                skill_key, scope, failed_command, canonical_command,
                                confirm_count, fail_streak, authority_state, sessions_json,
                                ttl_days, activated_at_ms, created_at, updated_at
                            ) VALUES(?,?,?,?,?,0,?,?,?,?,?,?)
                            """,
                            (
                                skey,
                                clean_scope,
                                failed_cmd,
                                norm_cmd,
                                count,
                                new_state,
                                json.dumps(sessions),
                                MSKILL_TTL_DAYS_DEFAULT,
                                act_ms,
                                now,
                                now,
                            ),
                        )
                        db.execute(
                            """
                            INSERT INTO micro_skill_events(skill_key,session_id,event_kind,previous_state,new_state,detail,created_at)
                            VALUES(?,?,?,?,?,?,?)
                            """,
                            (skey, clean_session, "OBSERVED_RECOVERY", "NONE", new_state, f"{failed_cmd} -> {norm_cmd}", now),
                        )
                        skill_update = {
                            "skill_key": skey,
                            "confirm_count": count,
                            "authority_state": new_state,
                            "canonical_command": norm_cmd,
                        }
                    else:
                        eff_prev = self._effective_skill_state(row, now_ms)
                        prev_state = row["authority_state"]
                        if eff_prev == SKILL_STALE:
                            # Start or continue fresh re-confirmation cycle after STALE
                            sessions = [] if prev_state != SKILL_STALE else json.loads(row["sessions_json"])
                            if clean_session not in sessions:
                                sessions.append(clean_session)
                            count = len(sessions)
                            new_state = SKILL_ACTIVE if count >= self.promotion_sessions else SKILL_STALE
                            act_ms = now_ms if new_state == SKILL_ACTIVE else int(row["activated_at_ms"] or 0)
                        else:
                            sessions = json.loads(row["sessions_json"])
                            if clean_session not in sessions:
                                sessions.append(clean_session)
                            count = len(sessions)
                            new_state = prev_state
                            if prev_state == SKILL_CANDIDATE and count >= self.promotion_sessions:
                                new_state = SKILL_ACTIVE
                            elif prev_state == SKILL_WEAKENED:
                                new_state = SKILL_ACTIVE
                            act_ms = now_ms if new_state == SKILL_ACTIVE else int(row["activated_at_ms"] or 0)
                        db.execute(
                            """
                            UPDATE micro_skills
                            SET confirm_count=?, fail_streak=0, authority_state=?, sessions_json=?,
                                activated_at_ms=?, updated_at=?
                            WHERE skill_key=?
                            """,
                            (count, new_state, json.dumps(sessions), act_ms, now, skey),
                        )
                        if new_state != eff_prev:
                            db.execute(
                                """
                                INSERT INTO micro_skill_events(skill_key,session_id,event_kind,previous_state,new_state,detail,created_at)
                                VALUES(?,?,?,?,?,?,?)
                                """,
                                (skey, clean_session, "PROMOTED", eff_prev, new_state, f"confirmed in {count} sessions", now),
                            )
                        skill_update = {
                            "skill_key": skey,
                            "confirm_count": count,
                            "authority_state": new_state,
                            "canonical_command": norm_cmd,
                        }
                    db.execute(
                        "DELETE FROM pending_failures WHERE session_id=? AND scope=?",
                        (clean_session, clean_scope),
                    )
            else:
                # Non-zero exit: update Loop Guard
                streak_row = db.execute(
                    "SELECT * FROM loop_streaks WHERE scope=?",
                    (clean_scope,),
                ).fetchone()
                if streak_row and streak_row["last_error_hash"] == err_sig:
                    streak = int(streak_row["streak_count"]) + 1
                else:
                    streak = 1

                if streak == 1:
                    action = LOOP_ALLOW
                    directive = None
                elif streak == 2:
                    action = LOOP_REDIRECT
                    directive = (
                        f"LOOP_GUARD REDIRECT [{clean_scope}]: identical error signature {err_sig[:12]} "
                        f"repeated twice on `{norm_cmd}`. Stop blind retries; inspect ScarStore/board constraints and change strategy."
                    )
                else:
                    action = LOOP_HALT
                    directive = (
                        f"LOOP_GUARD HALT [{clean_scope}]: identical error signature {err_sig[:12]} "
                        f"repeated {streak} times on `{norm_cmd}`. Execution blocked until strategy or inputs change."
                    )

                db.execute(
                    """
                    INSERT INTO loop_streaks(scope,last_error_hash,streak_count,last_command,last_exit_code,action,updated_at)
                    VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(scope) DO UPDATE SET
                        last_error_hash=excluded.last_error_hash,
                        streak_count=excluded.streak_count,
                        last_command=excluded.last_command,
                        last_exit_code=excluded.last_exit_code,
                        action=excluded.action,
                        updated_at=excluded.updated_at
                    """,
                    (clean_scope, err_sig, streak, norm_cmd, code, action, now),
                )
                loop_report = {
                    "scope": clean_scope,
                    "action": action,
                    "streak_count": streak,
                    "error_signature": err_sig,
                    "directive": directive,
                }

                # Record pending failure for FAIL -> OK discovery
                db.execute(
                    """
                    INSERT INTO pending_failures(session_id,scope,failed_command,error_hash,exit_code,observed_at)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(session_id,scope) DO UPDATE SET
                        failed_command=excluded.failed_command,
                        error_hash=excluded.error_hash,
                        exit_code=excluded.exit_code,
                        observed_at=excluded.observed_at
                    """,
                    (clean_session, clean_scope, norm_cmd, err_sig, code, now),
                )

                # Degrade authority if a canonical micro-skill itself failed
                matching_skills = db.execute(
                    """
                    SELECT * FROM micro_skills
                    WHERE scope=? AND canonical_command=? AND authority_state IN ('ACTIVE', 'WEAKENED')
                    """,
                    (clean_scope, norm_cmd),
                ).fetchall()
                for srow in matching_skills:
                    prev_state = srow["authority_state"]
                    fstreak = int(srow["fail_streak"]) + 1
                    new_state = SKILL_WEAKENED if prev_state == SKILL_ACTIVE and fstreak == 1 else SKILL_QUARANTINED
                    db.execute(
                        """
                        UPDATE micro_skills
                        SET fail_streak=?, authority_state=?, updated_at=?
                        WHERE skill_key=?
                        """,
                        (fstreak, new_state, now, srow["skill_key"]),
                    )
                    db.execute(
                        """
                        INSERT INTO micro_skill_events(skill_key,session_id,event_kind,previous_state,new_state,detail,created_at)
                        VALUES(?,?,?,?,?,?,?)
                        """,
                        (
                            srow["skill_key"],
                            clean_session,
                            "DEGRADED_ON_FAIL",
                            prev_state,
                            new_state,
                            f"canonical command exited with {code}",
                            now,
                        ),
                    )
                    skill_update = {
                        "skill_key": srow["skill_key"],
                        "authority_state": new_state,
                        "fail_streak": fstreak,
                        "transition": f"{prev_state}->{new_state}",
                    }

        return {
            "status": "PASS",
            "exit_code": code,
            "loop_guard": loop_report,
            "micro_skill_update": skill_update,
        }

    def check_command_allowed(self, scope: str, command: Sequence[str] | str) -> dict[str, Any]:
        """Pre-flight check before launching a command when loop guarding is enforced."""
        clean_scope = _clean_token(scope or "project", 160)
        norm_cmd = self._normalize_command(command)
        with self._session() as db:
            row = db.execute("SELECT * FROM loop_streaks WHERE scope=?", (clean_scope,)).fetchone()
        if row is None:
            return {"allowed": True, "action": LOOP_ALLOW, "streak_count": 0, "directive": None}
        same_cmd = row["last_command"] == norm_cmd
        if row["action"] == LOOP_HALT and same_cmd:
            return {
                "allowed": False,
                "action": LOOP_HALT,
                "streak_count": int(row["streak_count"]),
                "error_signature": row["last_error_hash"],
                "directive": (
                    f"LOOP_GUARD HALT [{clean_scope}]: `{norm_cmd}` is blocked after "
                    f"{row['streak_count']} identical failures ({row['last_error_hash'][:12]})."
                ),
            }
        if row["action"] in {LOOP_REDIRECT, LOOP_HALT} and same_cmd:
            return {
                "allowed": False,
                "action": row["action"],
                "streak_count": int(row["streak_count"]),
                "error_signature": row["last_error_hash"],
                "directive": (
                    f"LOOP_GUARD {row['action']} [{clean_scope}]: `{norm_cmd}` repeated identical failure "
                    f"({row['last_error_hash'][:12]}); change command or reset loop guard."
                ),
            }
        return {
            "allowed": True,
            "action": row["action"],
            "streak_count": int(row["streak_count"]),
            "error_signature": row["last_error_hash"],
            "directive": None,
        }

    def reset_loop_guard(self, scope: str | None = None, contract_key: str | None = None) -> dict[str, Any]:
        with self._session() as db:
            if scope:
                s_tok = _clean_token(scope, 160)
                cur = db.execute("DELETE FROM loop_streaks WHERE scope=?", (s_tok,))
                cur2 = db.execute("DELETE FROM ssd_acceptance_loop WHERE scope=?", (s_tok,))
                cleared = int(cur.rowcount) + int(cur2.rowcount)
            elif contract_key:
                ck = _clean_token(contract_key, 160)
                cur = db.execute("DELETE FROM ssd_acceptance_loop WHERE contract_id=?", (ck,))
                cleared = int(cur.rowcount)
            else:
                cur = db.execute("DELETE FROM loop_streaks")
                cur2 = db.execute("DELETE FROM ssd_acceptance_loop")
                cleared = int(cur.rowcount) + int(cur2.rowcount)
        return {"status": "PASS", "cleared": cleared}

    def record_acceptance_outcome(
        self,
        *,
        contract_key: str,
        acceptance_idx: int,
        scope: str,
        passed: bool,
        evidence_sha256: str = "",
        ts_ms: int | None = None,
    ) -> dict[str, Any]:
        """Track semantic acceptance loop streaks by (contract_key, acceptance_idx), immune to flag tweaks."""
        ck = _clean_token(contract_key, 160)
        sc = _clean_token(scope or "project", 160)
        idx = int(acceptance_idx)
        now_ms = int(ts_ms) if ts_ms is not None else (time.time_ns() // 1_000_000)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            if passed:
                db.execute(
                    "DELETE FROM ssd_acceptance_loop WHERE contract_id=? AND acceptance_idx=?",
                    (ck, idx),
                )
                return {
                    "contract_id": ck,
                    "acceptance_idx": idx,
                    "scope": sc,
                    "streak": 0,
                    "action": LOOP_ALLOW,
                    "directive": None,
                }
            row = db.execute(
                "SELECT streak FROM ssd_acceptance_loop WHERE contract_id=? AND acceptance_idx=?",
                (ck, idx),
            ).fetchone()
            streak = (int(row["streak"]) + 1) if row else 1
            if streak == 1:
                action = LOOP_ALLOW
                directive = None
            elif streak == 2:
                action = LOOP_REDIRECT
                directive = (
                    f"ACCEPTANCE_LOOP REDIRECT [{ck}#{idx}]: acceptance check #{idx} failed twice in `{sc}`. "
                    "Flag tweaks will not reset this counter; inspect ScarStore and contract invariants."
                )
            else:
                action = LOOP_HALT
                directive = (
                    f"ACCEPTANCE_LOOP HALT [{ck}#{idx}]: acceptance check #{idx} failed {streak} times in `{sc}`. "
                    "Forcing revert_and_block."
                )
            db.execute(
                """
                INSERT INTO ssd_acceptance_loop(contract_id, acceptance_idx, scope, streak, last_evidence, last_ts_ms)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(contract_id, acceptance_idx) DO UPDATE SET
                    scope=excluded.scope,
                    streak=excluded.streak,
                    last_evidence=excluded.last_evidence,
                    last_ts_ms=excluded.last_ts_ms
                """,
                (ck, idx, sc, streak, _clean_token(evidence_sha256, 200), now_ms),
            )
        return {
            "contract_id": ck,
            "acceptance_idx": idx,
            "scope": sc,
            "streak": streak,
            "action": action,
            "directive": directive,
        }

    def active_acceptance_loops(self) -> list[dict[str, Any]]:
        with self._session() as db:
            rows = db.execute(
                "SELECT * FROM ssd_acceptance_loop WHERE streak >= 2 ORDER BY contract_id, acceptance_idx"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            st = int(row["streak"])
            out.append({
                "contract_id": row["contract_id"],
                "acceptance_idx": int(row["acceptance_idx"]),
                "scope": row["scope"],
                "streak": st,
                "action": LOOP_HALT if st >= 3 else LOOP_REDIRECT,
                "last_evidence": row["last_evidence"],
                "last_ts_ms": row["last_ts_ms"],
            })
        return out

    @staticmethod
    def _now_ms() -> int:
        return _now_ms()

    @staticmethod
    def _effective_skill_state(row: Mapping[str, Any] | sqlite3.Row, now_ms: int) -> str:
        data = dict(row)
        raw = str(data.get("authority_state") or SKILL_CANDIDATE)
        if raw not in {SKILL_ACTIVE, SKILL_WEAKENED}:
            return raw
        ttl_days = int(data.get("ttl_days") or MSKILL_TTL_DAYS_DEFAULT)
        activated = int(data.get("activated_at_ms") or 0)
        if activated > 0 and now_ms > activated + (ttl_days * MSKILL_DAY_MS):
            return SKILL_STALE
        return raw

    def active_skills_for_context(self) -> list[dict[str, Any]]:
        """Return non-stale ACTIVE/WEAKENED micro-skills for context_state.json."""
        return self.list_skills(states=(SKILL_ACTIVE, SKILL_WEAKENED))

    def set_skill_state(
        self,
        skill_key: str,
        state: str,
        *,
        session_id: str = "operator",
        reason: str = "",
        ttl_days: int | None = None,
    ) -> dict[str, Any]:
        target = state.strip().upper()
        if target not in VALID_SKILL_STATES:
            raise ValueError(f"state must be one of {sorted(VALID_SKILL_STATES)}")
        now = _utc_now()
        now_ms = _now_ms()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM micro_skills WHERE skill_key=?", (skill_key,)).fetchone()
            if row is None:
                raise ValueError(f"unknown skill_key: {skill_key}")
            prev = self._effective_skill_state(row, now_ms)
            fail_streak = 0 if target == SKILL_ACTIVE else int(row["fail_streak"])
            act_ms = now_ms if target == SKILL_ACTIVE else int(row["activated_at_ms"] or 0)
            eff_ttl = int(ttl_days) if ttl_days is not None else int(row["ttl_days"] or MSKILL_TTL_DAYS_DEFAULT)
            db.execute(
                "UPDATE micro_skills SET authority_state=?, fail_streak=?, ttl_days=?, activated_at_ms=?, updated_at=? WHERE skill_key=?",
                (target, fail_streak, eff_ttl, act_ms, now, skill_key),
            )
            db.execute(
                """
                INSERT INTO micro_skill_events(skill_key,session_id,event_kind,previous_state,new_state,detail,created_at)
                VALUES(?,?,?,?,?,?,?)
                """,
                (skill_key, _clean_token(session_id, 120), "MANUAL_STATE_SET", prev, target, _clean_token(reason or "manual", 240), now),
            )
        return {"status": "PASS", "skill_key": skill_key, "previous_state": prev, "authority_state": target}

    def list_skills(self, *, states: Sequence[str] = (), include_all: bool = False) -> list[dict[str, Any]]:
        wanted = {s.upper() for s in states if s}
        now_ms = _now_ms()
        with self._session() as db:
            rows = db.execute("SELECT * FROM micro_skills ORDER BY scope, skill_key").fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            eff_state = self._effective_skill_state(row, now_ms)
            if not include_all and wanted and eff_state not in wanted:
                continue
            out.append(
                {
                    "skill_key": row["skill_key"],
                    "scope": row["scope"],
                    "failed_command": row["failed_command"],
                    "canonical_command": row["canonical_command"],
                    "confirm_count": int(row["confirm_count"]),
                    "fail_streak": int(row["fail_streak"]),
                    "stored_authority_state": row["authority_state"],
                    "authority_state": eff_state,
                    "effective_state": eff_state,
                    "ttl_days": int(row["ttl_days"] or MSKILL_TTL_DAYS_DEFAULT),
                    "activated_at_ms": int(row["activated_at_ms"] or 0),
                    "sessions": json.loads(row["sessions_json"]),
                    "updated_at": row["updated_at"],
                }
            )
        return out

    def register_tool(
        self,
        tool_name: str,
        *,
        category: str = "custom",
        schema_chars: int = 400,
        pinned: bool = False,
    ) -> dict[str, Any]:
        name = _clean_token(tool_name, 120)
        if not name:
            raise ValueError("tool_name is required")
        cat = category.strip().lower()
        if cat not in TOOL_CATEGORIES:
            raise ValueError(f"category must be one of {TOOL_CATEGORIES}")
        if int(schema_chars) < 0:
            raise ValueError("schema_chars must be non-negative")
        now = _utc_now()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM tool_registry WHERE tool_name=?", (name,)).fetchone()
            if existing is not None:
                slot = int(existing["slot"])
                db.execute(
                    """
                    UPDATE tool_registry
                    SET category=?, schema_chars=?, pinned=?, updated_at=?
                    WHERE tool_name=?
                    """,
                    (cat, int(schema_chars), 1 if pinned else 0, now, name),
                )
                status = existing["status"]
            else:
                max_slot_row = db.execute("SELECT COALESCE(MAX(slot), -1) AS m FROM tool_registry").fetchone()
                slot = int(max_slot_row["m"]) + 1
                status = "ACTIVE"
                db.execute(
                    """
                    INSERT INTO tool_registry(
                        tool_name, slot, category, schema_chars, pinned, status,
                        idle_prompts, idle_sessions_json, consecutive_unused_sessions,
                        total_calls, updated_at
                    ) VALUES(?,?,?,?,?,?,0,'[]',0,0,?)
                    """,
                    (name, slot, cat, int(schema_chars), 1 if pinned else 0, status, now),
                )
        return {
            "status": "PASS",
            "tool_name": name,
            "slot": slot,
            "bit_value": 1 << slot,
            "category": cat,
            "schema_chars": int(schema_chars),
            "pinned": bool(pinned),
            "tool_status": status,
        }

    def record_prompt_turn(
        self,
        *,
        session_id: str,
        invoked_tools: Sequence[str] = (),
        end_session: bool = False,
    ) -> dict[str, Any]:
        """Advance deterministic idle counters for one prompt (and optional session boundary)."""
        clean_session = _clean_token(session_id or "default", 120)
        used_set = {_clean_token(t, 120) for t in invoked_tools if _clean_token(t, 120)}
        now = _utc_now()
        newly_pruned: list[str] = []

        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT * FROM tool_registry ORDER BY slot").fetchall()
            for row in rows:
                name = row["tool_name"]
                if name in used_set:
                    db.execute(
                        """
                        UPDATE tool_registry
                        SET idle_prompts=0,
                            idle_sessions_json='[]',
                            consecutive_unused_sessions=0,
                            total_calls=total_calls + 1,
                            status='ACTIVE',
                            updated_at=?
                        WHERE tool_name=?
                        """,
                        (now, name),
                    )
                    continue

                if int(row["pinned"]) == 1 or row["status"] == "PRUNED":
                    continue

                idle_prompts = int(row["idle_prompts"]) + 1
                idle_sessions = json.loads(row["idle_sessions_json"])
                if clean_session not in idle_sessions:
                    idle_sessions.append(clean_session)
                consec_sessions = int(row["consecutive_unused_sessions"]) + (1 if end_session else 0)

                should_prune = (
                    (idle_prompts >= self.idle_prompts_threshold and len(idle_sessions) >= self.idle_min_sessions)
                    or (consec_sessions >= self.idle_consecutive_sessions)
                )
                new_status = "PRUNED" if should_prune else "ACTIVE"
                if should_prune:
                    newly_pruned.append(name)
                db.execute(
                    """
                    UPDATE tool_registry
                    SET idle_prompts=?,
                        idle_sessions_json=?,
                        consecutive_unused_sessions=?,
                        status=?,
                        updated_at=?
                    WHERE tool_name=?
                    """,
                    (idle_prompts, json.dumps(idle_sessions), consec_sessions, new_status, now, name),
                )
        return {"status": "PASS", "session_id": clean_session, "newly_pruned": newly_pruned}

    def restore_tool(self, tool_name: str) -> dict[str, Any]:
        name = _clean_token(tool_name, 120)
        now = _utc_now()
        with self._session() as db:
            cur = db.execute(
                """
                UPDATE tool_registry
                SET status='ACTIVE',
                    idle_prompts=0,
                    idle_sessions_json='[]',
                    consecutive_unused_sessions=0,
                    updated_at=?
                WHERE tool_name=?
                """,
                (now, name),
            )
            if not cur.rowcount:
                raise ValueError(f"unknown tool_name: {name}")
        return {"status": "PASS", "tool_name": name, "tool_status": "ACTIVE"}

    def compute_tool_mask(self, profile: str = "full") -> dict[str, Any]:
        prof = profile.strip().lower() or "full"
        if prof not in PROFILE_ALLOWED_CATEGORIES:
            raise ValueError(f"profile must be one of {sorted(PROFILE_ALLOWED_CATEGORIES)}")
        allowed_cats = PROFILE_ALLOWED_CATEGORIES[prof]
        with self._session() as db:
            rows = db.execute("SELECT * FROM tool_registry ORDER BY slot").fetchall()

        active_mask = 0
        full_mask = 0
        active_tools: list[str] = []
        pruned_tools: list[str] = []
        filtered_by_profile: list[str] = []
        saved_chars = 0
        total_chars = 0

        for row in rows:
            slot = int(row["slot"])
            bit = 1 << slot
            full_mask |= bit
            chars = int(row["schema_chars"])
            total_chars += chars
            if row["status"] == "PRUNED":
                pruned_tools.append(row["tool_name"])
                saved_chars += chars
            elif row["category"] not in allowed_cats and int(row["pinned"]) == 0:
                filtered_by_profile.append(row["tool_name"])
                saved_chars += chars
            else:
                active_mask |= bit
                active_tools.append(row["tool_name"])

        total_tokens = _estimate_tokens_int(total_chars)
        saved_tokens = _estimate_tokens_int(saved_chars)
        saving_permille = (saved_tokens * 1000) // total_tokens if total_tokens > 0 else 0

        return {
            "status": "PASS",
            "profile": prof,
            "active_mask": active_mask,
            "active_mask_hex": hex(active_mask),
            "full_mask": full_mask,
            "full_mask_hex": hex(full_mask),
            "active_tools": active_tools,
            "pruned_tools": pruned_tools,
            "filtered_by_profile": filtered_by_profile,
            "estimated_total_schema_tokens": total_tokens,
            "estimated_saved_schema_tokens": saved_tokens,
            "saving_permille": saving_permille,
        }

    def active_loop_alerts(self) -> list[dict[str, Any]]:
        with self._session() as db:
            rows = db.execute(
                "SELECT * FROM loop_streaks WHERE action IN ('REDIRECT', 'HALT') ORDER BY scope"
            ).fetchall()
        alerts: list[dict[str, Any]] = []
        for row in rows:
            alerts.append(
                {
                    "scope": row["scope"],
                    "action": row["action"],
                    "streak_count": int(row["streak_count"]),
                    "error_signature": row["last_error_hash"],
                    "last_command": row["last_command"],
                    "last_exit_code": int(row["last_exit_code"]),
                    "updated_at": row["updated_at"],
                }
            )
        return alerts

    def status(self, profile: str = "full") -> dict[str, Any]:
        skills = self.list_skills(include_all=True)
        counts = {state: 0 for state in sorted(VALID_SKILL_STATES)}
        for item in skills:
            counts[item["effective_state"]] = counts.get(item["effective_state"], 0) + 1
        mask = self.compute_tool_mask(profile=profile)
        alerts = self.active_loop_alerts()
        return {
            "status": "PASS",
            "schema_version": SCHEMA_VERSION,
            "arithmetic_policy": "ZERO_FLOAT_INTEGER_ONLY",
            "judge_model_used": False,
            "db_path": str(self.db_path),
            "micro_skill_counts": counts,
            "active_micro_skills": [s for s in skills if s["effective_state"] in {SKILL_ACTIVE, SKILL_WEAKENED}],
            "stale_micro_skills": [s for s in skills if s["effective_state"] == SKILL_STALE],
            "loop_alerts": alerts,
            "acceptance_loop_alerts": self.active_acceptance_loops(),
            "tool_mask": mask,
        }

    def context_lines(self, profile: str = "full", max_skills: int = 5) -> list[str]:
        """Compact lines suitable for resume/continuation context packets."""
        lines: list[str] = []
        for alert in self.active_loop_alerts():
            lines.append(
                f"- loop guard {alert['action']}: scope={alert['scope']} streak={alert['streak_count']} "
                f"sig={alert['error_signature'][:12]} cmd={alert['last_command']} (do not blind-retry)"
            )
        for acc in self.active_acceptance_loops():
            lines.append(
                f"- acceptance loop {acc['action']}: key={acc['contract_id']}#{acc['acceptance_idx']} "
                f"scope={acc['scope']} streak={acc['streak']} (flag changes do not reset acceptance streak)"
            )
        active = self.list_skills(states=(SKILL_ACTIVE, SKILL_WEAKENED))[-max_skills:]
        for item in active:
            tag = "micro-skill" if item["authority_state"] == SKILL_ACTIVE else "micro-skill [WEAKENED]"
            lines.append(
                f"- {tag}: scope={item['scope']} prefer `{item['canonical_command']}` "
                f"instead of `{item['failed_command']}` (confirmed={item['confirm_count']} sessions)"
            )
        mask = self.compute_tool_mask(profile=profile)
        if mask["full_mask"] > 0:
            lines.append(
                f"- tool bitmask ({mask['profile']}): active={mask['active_mask_hex']} "
                f"({len(mask['active_tools'])} active, {len(mask['pruned_tools'])} pruned, "
                f"saved_tokens={mask['estimated_saved_schema_tokens']})"
            )
        return lines
