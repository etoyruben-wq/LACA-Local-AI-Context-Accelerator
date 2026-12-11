"""SSD Enforcement Layer for LACA 1.0 (Zero-Float, Zero-External-Deps).

Provides:
1. Admin token enforcement (`require_admin_token` reusing `coordination._verify_admin`)
   with immutable audit logging into `AI_STATE/coordination.sqlite::ssd_admin_audit`.
2. Dependency-free contract parser & validator (`parse_contract_text` / `validate_contract`)
   supporting JSON and strict YAML-subset `ssd-contract-v1` manifests.
3. Execution Contract state machine stored in existing SQLite databases:
   - `AI_STATE/coordination.sqlite`: `ssd_contracts`, `ssd_gates`, `ssd_verifier_runs`, `ssd_admin_audit`
   - `AI_STATE/continuity.sqlite`: `ssd_reverts`
   - `AI_STATE/economizer.sqlite`: `ssd_acceptance_loop`
   - `AI_STATE/workspace/ssd_staging_map.json` + `staging/contract-<id>/` + `backups/contract-<id>/`
4. Isolated Verifier (`SSDController.verify`) executing declarative `acceptance[]` commands
   and checks (`hash_unchanged`, `modified_files_subset_of`, `promised_outputs`) inside an
   isolated overlay tree before promoting staging to live tree, or auto-reverting from backups.
"""
from __future__ import annotations

import functools
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from .coordination import CoordinationStore
from .economizer import LOOP_HALT, PROFILE_ALLOWED_CATEGORIES, TokenEconomizer

CONTRACT_STATES = {
    "PROPOSED",
    "LOCKED",
    "EXECUTING",
    "COMMITTED",
    "REVERTING",
    "REVERTED",
    "BLOCKED",
    "CANCELLED",
    "REJECTED",
}
TERMINAL_STATES = {"COMMITTED", "REVERTED", "BLOCKED", "CANCELLED", "REJECTED"}
ON_FAIL_MODES = {"revert_and_block", "block_only", "ask_admin"}
CHECK_KINDS = {"hash_unchanged", "modified_files_subset_of"}
SSD_MARKER_FILES = {"START.json", "DONE.json", "ABORT.json", "agent_reasoning.log"}
CONTEXT_TTL_MS_DEFAULT = 60_000

PROFILE_DEFAULT_TOOLS: dict[str, list[str]] = {
    "c11_build": ["fs", "gcc", "git", "python_test"],
    "rtl_fpga": ["fs", "iverilog", "verilator", "yosys", "gw_sh", "git", "python_test"],
    "python_test": ["fs", "python_test", "git"],
    "docs_audit": ["fs", "read_only_grep"],
    "full": ["fs", "gcc", "iverilog", "verilator", "yosys", "gw_sh", "git", "python_test", "browser_mcp"],
}


class SSDAgentError(RuntimeError):
    """Structured machine-readable error emitted on stderr for agent commands."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        must_acknowledge: bool = False,
        exit_code: int = 13,
    ):
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.must_acknowledge = bool(must_acknowledge)
        self.exit_code = int(exit_code)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error_code": self.error_code,
            "message": self.message,
            "must_acknowledge": self.must_acknowledge,
        }


def _canonical_context_bytes(payload: Mapping[str, Any]) -> bytes:
    """Platform-independent canonical LF UTF-8/ASCII JSON serialization (never CRLF)."""
    raw = json.dumps(dict(payload), indent=2, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return raw.replace(b"\r\n", b"\n") + b"\n"


def _atomic_json_write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "wb") as stream:
        stream.write(_canonical_context_bytes(payload))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_rel_path(root: Path, raw_path: str, *, allow_dir_prefix: bool = False) -> str:
    cleaned = str(raw_path or "").strip().replace("\\", "/")
    is_dir_hint = cleaned.endswith("/")
    cleaned = cleaned.strip("/")
    if not cleaned or cleaned == "." or raw_path.startswith(("/", "\\")) or (len(raw_path) > 1 and raw_path[1] == ":"):
        raise ValueError(f"path must be project-relative: {raw_path!r}")
    parts = cleaned.split("/")
    if any(p in {".", "..", ""} for p in parts):
        raise ValueError(f"invalid relative path segments: {raw_path!r}")
    resolved = root.joinpath(*parts).resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"path escapes project root: {raw_path!r}")
    rel = resolved.relative_to(root).as_posix()
    if allow_dir_prefix and (is_dir_hint or resolved.is_dir()):
        return rel + "/"
    return rel


def verify_operator_admin_token(
    root: str | Path,
    *,
    action: str,
    detail: str = "",
    contract_id: str | None = None,
    credential: str | None = None,
) -> None:
    """Verify LACA_COORD_ADMIN_TOKEN against ~/.config/laca/coord_admin_token.sha256 and record audit."""
    root_path = Path(root).resolve()
    coord_db = root_path.joinpath("AI_STATE", "coordination.sqlite")
    store = CoordinationStore(coord_db)
    token = credential if credential is not None else os.environ.get("LACA_COORD_ADMIN_TOKEN")
    store._verify_admin(token)
    with store._session() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS ssd_admin_audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_ms INTEGER NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                contract_id TEXT,
                detail TEXT NOT NULL
            )
            """
        )
        db.execute(
            "INSERT INTO ssd_admin_audit(ts_ms, actor, action, contract_id, detail) VALUES(?,?,?,?,?)",
            (_now_ms(), "operator_admin", action, contract_id, detail[:500]),
        )


def require_admin_token(action_name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator enforcing LACA_COORD_ADMIN_TOKEN on privileged CLI/API operations."""
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            root = "."
            if args and hasattr(args[0], "root"):
                root = getattr(args[0], "root")
            elif "root" in kwargs:
                root = kwargs["root"]
            try:
                verify_operator_admin_token(root, action=action_name, detail=fn.__name__)
            except PermissionError as exc:
                print(f"BLOCKED: admin token required ({exc})", file=sys.stderr)
                raise SystemExit(13) from exc
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx].rstrip()
    return line.rstrip()


def _parse_inline_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return ""
    if text in {"null", "None", "~"}:
        return None
    if text in {"true", "True"}:
        return True
    if text in {"false", "False"}:
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        if text.startswith('"'):
            return json.loads(text)
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        return json.loads(text)
    if text.startswith("{") and text.endswith("}"):
        # Quote bare YAML flow-mapping keys like { id: "a1", exit_code: 0 }
        normalized = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_-]*)\s*:", r'\1"\2":', text)
        return json.loads(normalized)
    return text


def parse_contract_text(raw_text: str) -> dict[str, Any]:
    """Parse contract manifest from JSON or dependency-free ssd-contract-v1 YAML subset."""
    stripped = raw_text.strip()
    if not stripped:
        raise ValueError("empty contract text")
    if stripped.startswith("{"):
        parsed = json.loads(stripped)
        if not isinstance(parsed, dict):
            raise ValueError("contract root must be an object")
        return parsed

    lines: list[tuple[int, str]] = []
    for raw_line in raw_text.splitlines():
        cleaned = _strip_yaml_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    def parse_block(index: int, min_indent: int) -> tuple[Any, int]:
        if index >= len(lines):
            return {}, index
        first_indent, first_content = lines[index]
        if first_indent < min_indent:
            return {}, index
        is_list = first_content.startswith("- ") or first_content == "-"
        if is_list:
            items: list[Any] = []
            cur = index
            while cur < len(lines):
                ind, content = lines[cur]
                if ind < first_indent:
                    break
                if ind > first_indent:
                    raise ValueError(f"unexpected list indentation at: {content}")
                if not (content.startswith("- ") or content == "-"):
                    break
                rest = content[2:].strip() if content.startswith("- ") else ""
                cur += 1
                if not rest:
                    child, cur = parse_block(cur, first_indent + 1)
                    items.append(child)
                elif rest.startswith("{") or rest.startswith("["):
                    # Possibly multi-line flow collection or single-line
                    buf = rest
                    while (buf.count("[") > buf.count("]") or buf.count("{") > buf.count("}")) and cur < len(lines):
                        buf += " " + lines[cur][1]
                        cur += 1
                    items.append(_parse_inline_scalar(buf))
                elif ":" in rest and not (rest.startswith('"') or rest.startswith("'")):
                    k, _, v_raw = rest.partition(":")
                    k = _parse_inline_scalar(k)
                    v_str = v_raw.strip()
                    item_dict: dict[str, Any] = {}
                    if v_str:
                        buf = v_str
                        while (buf.count("[") > buf.count("]") or buf.count("{") > buf.count("}")) and cur < len(lines):
                            buf += " " + lines[cur][1]
                            cur += 1
                        item_dict[str(k)] = _parse_inline_scalar(buf)
                    else:
                        child, cur = parse_block(cur, first_indent + 1)
                        item_dict[str(k)] = child
                    while cur < len(lines) and lines[cur][0] > first_indent:
                        sub_ind = lines[cur][0]
                        sub_map, cur = parse_block(cur, sub_ind)
                        if isinstance(sub_map, dict):
                            item_dict.update(sub_map)
                    items.append(item_dict)
                else:
                    items.append(_parse_inline_scalar(rest))
            return items, cur

        mapping: dict[str, Any] = {}
        cur = index
        while cur < len(lines):
            ind, content = lines[cur]
            if ind < first_indent:
                break
            if ind > first_indent:
                raise ValueError(f"unexpected mapping indentation at: {content}")
            if content.startswith("- ") or content == "-":
                break
            if ":" not in content:
                raise ValueError(f"expected key: value at: {content}")
            k_raw, _, v_raw = content.partition(":")
            key = str(_parse_inline_scalar(k_raw))
            v_str = v_raw.strip()
            cur += 1
            if v_str:
                buf = v_str
                while (buf.count("[") > buf.count("]") or buf.count("{") > buf.count("}")) and cur < len(lines):
                    buf += " " + lines[cur][1]
                    cur += 1
                mapping[key] = _parse_inline_scalar(buf)
            else:
                if cur < len(lines) and lines[cur][0] > first_indent:
                    child, cur = parse_block(cur, lines[cur][0])
                    mapping[key] = child
                else:
                    mapping[key] = {}
        return mapping, cur

    parsed, _ = parse_block(0, 0)
    if not isinstance(parsed, dict):
        raise ValueError("contract root must be a mapping")
    return parsed


def validate_contract(root: Path, raw_contract: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and canonicalize an SSD execution contract."""
    body = dict(raw_contract.get("contract") if isinstance(raw_contract.get("contract"), Mapping) else raw_contract)
    cid = str(body.get("id") or "auto").strip()
    if cid in {"", "auto", "uuid-v4"}:
        cid = " ssd-" + uuid.uuid4().hex[:16]
        cid = cid.strip()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{3,80}", cid):
        raise ValueError(f"invalid contract id: {cid!r}")

    task = str(body.get("task") or "").strip()
    if not task:
        raise ValueError("contract.task is required")

    scope_raw = body.get("scope")
    if not isinstance(scope_raw, Mapping):
        raise ValueError("contract.scope object is required")
    raw_in = scope_raw.get("in")
    raw_out = scope_raw.get("out", [])
    if not isinstance(raw_in, list) or not raw_in:
        raise ValueError("contract.scope.in must be a non-empty list")
    if not isinstance(raw_out, list):
        raise ValueError("contract.scope.out must be a list")

    scope_in = [_normalize_rel_path(root, str(p), allow_dir_prefix=True) for p in raw_in]
    scope_out = [_normalize_rel_path(root, str(p), allow_dir_prefix=True) for p in raw_out]

    # Reject overlapping scope.in and scope.out
    for sin in scope_in:
        sin_clean = sin.rstrip("/")
        for sout in scope_out:
            sout_clean = sout.rstrip("/")
            if sin_clean == sout_clean or sin_clean.startswith(sout_clean + "/") or sout_clean.startswith(sin_clean + "/"):
                raise ValueError(f"scope.in {sin!r} overlaps forbidden scope.out {sout!r}")

    max_files = int(scope_raw.get("max_files_touched", max(len(scope_in), 16)))
    max_lines = int(scope_raw.get("max_lines_changed", 5000))
    if max_files < 1 or max_lines < 1:
        raise ValueError("max_files_touched and max_lines_changed must be >= 1")

    baseline_raw = scope_raw.get("baseline") or {}
    if not isinstance(baseline_raw, Mapping):
        raise ValueError("scope.baseline must be a mapping")
    baseline: dict[str, str] = {}
    for b_path, b_hash in baseline_raw.items():
        norm_b = _normalize_rel_path(root, str(b_path), allow_dir_prefix=False)
        digest = str(b_hash).removeprefix("sha256:").strip().lower()
        baseline[norm_b] = digest

    # Auto-populate baseline hashes for existing files under scope.out
    for sout in scope_out:
        target = root.joinpath(*sout.rstrip("/").split("/"))
        if target.is_file():
            rel = target.relative_to(root).as_posix()
            baseline.setdefault(rel, _sha256_file(target))
        elif target.is_dir():
            for child in sorted(target.rglob("*")):
                if child.is_file() and "__pycache__" not in child.parts and child.suffix != ".pyc":
                    rel = child.relative_to(root).as_posix()
                    baseline.setdefault(rel, _sha256_file(child))

    acc_raw = body.get("acceptance")
    if not isinstance(acc_raw, list) or not acc_raw:
        raise ValueError("contract.acceptance must be a non-empty list")

    acceptance: list[dict[str, Any]] = []
    promised_outputs: list[dict[str, Any]] = []
    for idx, entry in enumerate(acc_raw):
        if not isinstance(entry, Mapping):
            raise ValueError(f"acceptance[{idx}] must be an object")
        if "promised_outputs" in entry and "kind" not in entry:
            raw_po = entry.get("promised_outputs") or []
            if not isinstance(raw_po, list):
                raise ValueError("promised_outputs must be a list")
            for po in raw_po:
                promised_outputs.append({
                    "path": _normalize_rel_path(root, str(po["path"])),
                    "sha256": po.get("sha256"),
                    "must_exist": bool(po.get("must_exist", True)),
                })
            continue
        aid = str(entry.get("id") or f"ac-{idx + 1}").strip()
        kind = str(entry.get("kind") or "").strip()
        if kind == "command":
            cmd = entry.get("cmd")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
                raise ValueError(f"acceptance {aid}: cmd must be a non-empty string list")
            expect = entry.get("expect") or {}
            exit_code = int(expect.get("exit_code", 0))
            timeout_ms = int(expect.get("timeout_ms", 60000))
            if timeout_ms < 100:
                raise ValueError(f"acceptance {aid}: timeout_ms must be >= 100")
            cwd = str(entry.get("cwd") or ".").strip()
            if cwd != ".":
                cwd = _normalize_rel_path(root, cwd, allow_dir_prefix=True).rstrip("/")
            env_map = {str(k): str(v) for k, v in (entry.get("env") or {}).items()}
            acceptance.append({
                "id": aid,
                "kind": "command",
                "cmd": list(cmd),
                "expect": {"exit_code": exit_code, "timeout_ms": timeout_ms},
                "cwd": cwd,
                "env": env_map,
            })
        elif kind == "check":
            chk = str(entry.get("check") or "").strip()
            if chk not in CHECK_KINDS:
                raise ValueError(f"acceptance {aid}: unsupported check {chk!r}")
            raw_paths = entry.get("paths") or []
            norm_paths = [_normalize_rel_path(root, str(p), allow_dir_prefix=True) for p in raw_paths]
            acceptance.append({
                "id": aid,
                "kind": "check",
                "check": chk,
                "paths": norm_paths,
                "against": str(entry.get("against") or "scope.baseline"),
                "subset": str(entry.get("subset") or "scope.in"),
            })
        else:
            raise ValueError(f"acceptance {aid}: kind must be 'command' or 'check'")

    for po in (body.get("promised_outputs") or []):
        promised_outputs.append({
            "path": _normalize_rel_path(root, str(po["path"])),
            "sha256": po.get("sha256"),
            "must_exist": bool(po.get("must_exist", True)),
        })

    if not acceptance:
        raise ValueError("contract.acceptance must include at least one command or check")

    on_fail = str(body.get("on_fail") or "revert_and_block").strip()
    if on_fail not in ON_FAIL_MODES:
        raise ValueError(f"on_fail must be one of {sorted(ON_FAIL_MODES)}")

    idem_key = str(body.get("idempotency_key") or "").strip()
    if not idem_key:
        raise ValueError("contract.idempotency_key is required")

    ttl_ms = int(body.get("ttl_ms", 1800000))
    if ttl_ms < 1000:
        raise ValueError("contract.ttl_ms must be >= 1000")

    context_ttl_ms = int(body.get("context_ttl_ms", CONTEXT_TTL_MS_DEFAULT))
    if context_ttl_ms < 1000:
        raise ValueError("contract.context_ttl_ms must be >= 1000")

    profile = str(body.get("profile") or "full").strip().lower()
    if profile not in PROFILE_ALLOWED_CATEGORIES:
        raise ValueError(f"profile must be one of {sorted(PROFILE_ALLOWED_CATEGORIES)}")

    return {
        "id": cid,
        "schema_version": str(body.get("schema_version") or "ssd-1"),
        "created_at_ms": int(body.get("created_at_ms") or _now_ms()),
        "created_by": str(body.get("created_by") or "LACA_Verifier"),
        "proposer_agent": str(body.get("proposer_agent") or "agent"),
        "task": task,
        "scope": {
            "in": scope_in,
            "out": scope_out,
            "baseline": baseline,
            "max_files_touched": max_files,
            "max_lines_changed": max_lines,
        },
        "acceptance": acceptance,
        "promised_outputs": promised_outputs,
        "on_fail": on_fail,
        "idempotency_key": idem_key,
        "ttl_ms": ttl_ms,
        "context_ttl_ms": context_ttl_ms,
        "profile": profile,
    }


def _path_matches_prefixes(rel_path: str, prefixes: Sequence[str]) -> bool:
    for pref in prefixes:
        clean = pref.rstrip("/")
        if rel_path == clean or rel_path.startswith(clean + "/"):
            return True
    return False


def _infer_tool_category(binary_name: str) -> str | None:
    base = Path(binary_name).name.casefold()
    if base in {"iverilog", "vvp", "verilator", "yosys", "gw_sh", "gw_sh.exe"}:
        return "hdl_sim"
    if base in {"gcc", "g++", "clang", "clang++", "cl", "cmake", "make", "ninja", "cargo", "rustc"}:
        return "native_build"
    if base in {"pytest", "python", "python3", "python.exe"}:
        return "test_runner"
    if base in {"curl", "wget"}:
        return "web_mcp"
    return None


class SSDController:
    """Thin deterministic enforcement controller layered over existing LACA SQLite databases."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.state_root = self.root.joinpath("AI_STATE")
        self.coord_db = self.state_root.joinpath("coordination.sqlite")
        self.cont_db = self.state_root.joinpath("workspace", "continuity.sqlite")
        self.econ_db = self.state_root.joinpath("economizer.sqlite")
        self.staging_map_path = self.state_root.joinpath("workspace", "ssd_staging_map.json")
        self.out_root = self.root.joinpath("AI_OUT")
        self.context_projection_path = self.out_root.joinpath("context_state.json")
        self.staging_root = self.root.joinpath("staging")
        self.backups_root = self.root.joinpath("backups")
        self._init_tables()

    @contextmanager
    def _sqlite(self, db_path: Path) -> Iterator[sqlite3.Connection]:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()

    def _init_tables(self) -> None:
        with self._sqlite(self.coord_db) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS ssd_contracts (
                    contract_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL,
                    state TEXT NOT NULL,
                    proposer_agent TEXT NOT NULL,
                    profile TEXT NOT NULL,
                    on_fail TEXT NOT NULL,
                    ttl_ms INTEGER NOT NULL,
                    lease_hash TEXT,
                    created_at_ms INTEGER NOT NULL,
                    locked_at_ms INTEGER,
                    updated_at_ms INTEGER NOT NULL,
                    contract_json TEXT NOT NULL,
                    baseline_live_json TEXT NOT NULL,
                    evidence_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_ssd_idem ON ssd_contracts(idempotency_key, state);
                CREATE TABLE IF NOT EXISTS ssd_gates (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    contract_id TEXT NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    evidence_sha256 TEXT,
                    detail TEXT NOT NULL,
                    ts_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ssd_verifier_runs (
                    run_id TEXT PRIMARY KEY,
                    contract_id TEXT NOT NULL,
                    verifier_user TEXT NOT NULL,
                    verifier_pid INTEGER NOT NULL,
                    started_ms INTEGER NOT NULL,
                    finished_ms INTEGER NOT NULL,
                    verdict TEXT NOT NULL,
                    evidence_sha256 TEXT NOT NULL,
                    report_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ssd_admin_audit (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_ms INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    contract_id TEXT,
                    detail TEXT NOT NULL
                );
                """
            )
        with self._sqlite(self.cont_db) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS ssd_reverts (
                    revert_id TEXT PRIMARY KEY,
                    contract_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    evidence_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    restored_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                """
            )
        TokenEconomizer(self.root, self.econ_db)

    def _apply_windows_contract_acl(self, stage_dir: Path) -> None:
        """Apply optional per-contract NTFS RW_FILES_ONLY ACL on Windows 11 when LACA_AGENT_USER is set."""
        if os.name != "nt":
            return
        agent_user = os.environ.get("LACA_AGENT_USER", "").strip()
        if not agent_user:
            return
        verifier_user = os.environ.get("USERNAME", "").strip()
        subprocess.run(["icacls", str(stage_dir), "/inheritance:r"], capture_output=True, check=False)
        grants = ["SYSTEM:(OI)(CI)F", "Administrators:(OI)(CI)F", f"{agent_user}:(OI)(CI)(RX,WD,AD,WA,WEA,DE)"]
        if verifier_user:
            grants.insert(0, f"{verifier_user}:(OI)(CI)F")
        for g in grants:
            subprocess.run(["icacls", str(stage_dir), "/grant", g], capture_output=True, check=False)
        subprocess.run(["icacls", str(stage_dir), "/deny", f"{agent_user}:(OI)(CI)(DC,WDAC,WO)"], capture_output=True, check=False)
        subprocess.run(["icacls", str(stage_dir), "/deny", f"{agent_user}:(DE)"], capture_output=True, check=False)

    def export_context_projection(self, contract_id: str | None = None) -> dict[str, Any]:
        """Generate read-only AI_OUT/context_state.json so LACA_Agent never opens AI_STATE/*.sqlite."""
        now_ms = _now_ms()
        with self._sqlite(self.coord_db) as db:
            if contract_id:
                row = db.execute("SELECT * FROM ssd_contracts WHERE contract_id=?", (contract_id,)).fetchone()
            else:
                row = db.execute(
                    """
                    SELECT * FROM ssd_contracts
                    WHERE state IN ('LOCKED', 'EXECUTING')
                    ORDER BY updated_at_ms DESC LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    row = db.execute("SELECT * FROM ssd_contracts ORDER BY updated_at_ms DESC LIMIT 1").fetchone()

        profile = "full"
        active_contract_obj: dict[str, Any] | None = None
        idem_key = ""
        ctx_ttl_ms = CONTEXT_TTL_MS_DEFAULT
        if row is not None:
            c_body = json.loads(row["contract_json"])
            profile = row["profile"]
            idem_key = row["idempotency_key"]
            ctx_ttl_ms = int(c_body.get("context_ttl_ms") or CONTEXT_TTL_MS_DEFAULT)
            locked_ms = int(row["locked_at_ms"] or row["created_at_ms"])
            lease_exp = locked_ms + int(row["ttl_ms"])
            stage_check = self.staging_root.joinpath(f"contract-{row['contract_id']}")
            eff_contract_state = row["state"]
            if eff_contract_state == "LOCKED" and stage_check.joinpath("START.json").is_file():
                eff_contract_state = "EXECUTING"
            active_contract_obj = {
                "id": row["contract_id"],
                "idempotency_key": idem_key,
                "task": c_body.get("task", ""),
                "state": eff_contract_state,
                "staging_path": f"staging/contract-{row['contract_id']}",
                "scope_in": c_body["scope"]["in"],
                "scope_out": c_body["scope"]["out"],
                "promised_outputs": [p["path"] for p in c_body.get("promised_outputs", [])],
                "lease_token_sha256": f"sha256:{row['lease_hash']}" if row["lease_hash"] else None,
                "lease_expires_at_ms": lease_exp,
                "profile": profile,
            }

        econ = TokenEconomizer(self.root, self.econ_db)
        econ_st = econ.status(profile=profile)
        tmask = econ_st["tool_mask"]
        active_tools = tmask["active_tools"] if tmask["full_mask"] > 0 else list(PROFILE_DEFAULT_TOOLS.get(profile, PROFILE_DEFAULT_TOOLS["full"]))
        pruned_tools = list(tmask["pruned_tools"])
        forbidden_tools = sorted(set(tmask["filtered_by_profile"]) | set(pruned_tools))
        if tmask["full_mask"] == 0:
            all_def = set(PROFILE_DEFAULT_TOOLS["full"])
            forbidden_tools = sorted(all_def - set(active_tools))

        loop_obj: dict[str, Any] = {
            "state": "OK",
            "streak": 0,
            "acceptance_idx": None,
            "last_failed_sha256": None,
            "reason": None,
            "must_acknowledge_before_next_action": False,
        }
        acc_alerts = econ_st.get("acceptance_loop_alerts", [])
        matching_acc = [a for a in acc_alerts if (not idem_key or a["contract_id"] == idem_key)] or acc_alerts
        if matching_acc:
            top = max(matching_acc, key=lambda x: int(x["streak"]))
            st_cnt = int(top["streak"])
            l_state = "HALT" if st_cnt >= 3 else "REDIRECT"
            loop_obj = {
                "state": l_state,
                "streak": st_cnt,
                "acceptance_idx": int(top["acceptance_idx"]),
                "last_failed_sha256": f"sha256:{top['last_evidence']}" if top.get("last_evidence") else None,
                "reason": (
                    f"acceptance[{top['acceptance_idx']}] failed {st_cnt}x in a row — auto-revert triggered"
                    if l_state == "HALT"
                    else f"acceptance[{top['acceptance_idx']}] failed {st_cnt}x in a row; flags changed, semantics identical"
                ),
                "must_acknowledge_before_next_action": True,
            }
        elif econ_st.get("loop_alerts"):
            top_l = max(econ_st["loop_alerts"], key=lambda x: int(x["streak_count"]))
            st_cnt = int(top_l["streak_count"])
            l_state = "HALT" if top_l["action"] == "HALT" else "REDIRECT"
            loop_obj = {
                "state": l_state,
                "streak": st_cnt,
                "acceptance_idx": None,
                "last_failed_sha256": f"sha256:{top_l['error_signature']}",
                "reason": f"command `{top_l['last_command']}` repeated identical failure {st_cnt}x in `{top_l['scope']}`",
                "must_acknowledge_before_next_action": True,
            }

        micro_skills_out = [
            {
                "id": sk["skill_key"],
                "scope": sk["scope"],
                "rule": f"use `{sk['canonical_command']}` instead of `{sk['failed_command']}`",
                "state": sk["authority_state"],
                "confidence_sessions": int(sk["confirm_count"]),
            }
            for sk in econ_st.get("active_micro_skills", [])
        ]

        try:
            gen_user = getpass.getuser()
        except Exception:
            gen_user = "LACA_Verifier"

        proj_id = "project:" + _sha256_bytes(str(self.root).encode("utf-8"))[:16]
        base_payload: dict[str, Any] = {
            "schema": "ssd-context-v1",
            "generated_at_ms": now_ms,
            "expires_at_ms": now_ms + ctx_ttl_ms,
            "generated_by": gen_user,
            "project_id": proj_id,
            "active_contract": active_contract_obj,
            "tool_mask": {
                "profile": profile,
                "active_tools": active_tools,
                "pruned_tools": pruned_tools,
                "forbidden_tools": forbidden_tools,
                "mask_hex": tmask["active_mask_hex"],
            },
            "loop_guard": loop_obj,
            "micro_skills": micro_skills_out,
        }
        digest = _sha256_bytes(_canonical_context_bytes(base_payload))
        payload = dict(base_payload, context_state_sha256=f"sha256:{digest}")
        _atomic_json_write(self.context_projection_path, payload)
        if loop_obj["state"] in {"REDIRECT", "HALT"}:
            _atomic_json_write(self.out_root.joinpath(f"LOOP_GUARD_{loop_obj['state']}.json"), loop_obj)
        return payload

    def _read_staging_map(self) -> dict[str, Any]:
        if not self.staging_map_path.is_file():
            return {"schema_version": 1, "contracts": {}}
        return json.loads(self.staging_map_path.read_text(encoding="utf-8"))

    def _write_staging_map(self, payload: Mapping[str, Any]) -> None:
        self.staging_map_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.staging_map_path.with_name(f".ssd_staging_map.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.staging_map_path)

    def _collect_scope_in_files(self, scope_in: Sequence[str]) -> list[str]:
        matched: set[str] = set()
        for item in scope_in:
            clean = item.rstrip("/")
            target = self.root.joinpath(*clean.split("/"))
            if target.is_file():
                matched.add(target.relative_to(self.root).as_posix())
            elif target.is_dir():
                for child in sorted(target.rglob("*")):
                    if child.is_file() and "__pycache__" not in child.parts and child.suffix != ".pyc":
                        matched.add(child.relative_to(self.root).as_posix())
        return sorted(matched)

    def _check_profile_compatibility(self, contract: Mapping[str, Any]) -> tuple[bool, str]:
        allowed = PROFILE_ALLOWED_CATEGORIES[contract["profile"]]
        for item in contract["acceptance"]:
            if item["kind"] != "command":
                continue
            cmd = item["cmd"]
            # Check both wrapper tool flag (--tool X) and direct executable
            candidates = [cmd[0]]
            if "--tool" in cmd:
                t_idx = cmd.index("--tool")
                if t_idx + 1 < len(cmd):
                    candidates.append(cmd[t_idx + 1])
            if "--" in cmd:
                d_idx = cmd.index("--")
                if d_idx + 1 < len(cmd):
                    candidates.append(cmd[d_idx + 1])
            for cand in candidates:
                cat = _infer_tool_category(cand)
                if cat is not None and cat not in allowed:
                    return False, f"profile {contract['profile']!r} forbids tool {cand!r} (category {cat})"
        # Also forbid HDL files in scope.in when profile is c11_build or python_test
        if "hdl_sim" not in allowed:
            for sin in contract["scope"]["in"]:
                if sin.endswith((".v", ".sv", ".vhd")):
                    return False, f"profile {contract['profile']!r} forbids HDL target {sin!r}"
        return True, ""

    def propose_and_lock(
        self,
        raw_contract: Mapping[str, Any] | str,
        *,
        admin_credential: str | None = None,
    ) -> dict[str, Any]:
        """Validate contract, enforce idempotency & tool-mask gates, create CoW staging & backups, and transition PROPOSED -> LOCKED."""
        verify_operator_admin_token(
            self.root,
            action="ssd_contract_lock",
            detail="propose_and_lock",
            credential=admin_credential,
        )
        parsed = parse_contract_text(raw_contract) if isinstance(raw_contract, str) else dict(raw_contract)
        contract = validate_contract(self.root, parsed)
        cid = contract["id"]
        now_ms = _now_ms()

        ok_prof, prof_reason = self._check_profile_compatibility(contract)

        with self._sqlite(self.coord_db) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM ssd_contracts WHERE contract_id=?", (cid,)).fetchone():
                raise ValueError(f"contract_id already exists: {cid}")
            active_dup = db.execute(
                """
                SELECT contract_id, state FROM ssd_contracts
                WHERE idempotency_key=? AND state NOT IN ('COMMITTED','REVERTED','CANCELLED','REJECTED')
                LIMIT 1
                """,
                (contract["idempotency_key"],),
            ).fetchone()
            if active_dup is not None:
                raise ValueError(
                    f"active contract {active_dup['contract_id']} ({active_dup['state']}) already holds "
                    f"idempotency_key={contract['idempotency_key']!r}"
                )

            if not ok_prof:
                db.execute(
                    """
                    INSERT INTO ssd_contracts VALUES(?,?,?,?,?,?,?,NULL,?,NULL,?,?,?,NULL)
                    """,
                    (
                        cid,
                        contract["idempotency_key"],
                        "REJECTED",
                        contract["proposer_agent"],
                        contract["profile"],
                        contract["on_fail"],
                        contract["ttl_ms"],
                        now_ms,
                        now_ms,
                        json.dumps(contract, ensure_ascii=False, sort_keys=True),
                        "{}",
                    ),
                )
                db.execute(
                    "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                    (cid, "PROPOSED", "REJECTED", "LACA_Verifier", None, prof_reason, now_ms),
                )
        if not ok_prof:
            self.export_context_projection(cid)
            return {"status": "REJECTED", "contract_id": cid, "state": "REJECTED", "reason": prof_reason}

        with self._sqlite(self.coord_db) as db:
            db.execute("BEGIN IMMEDIATE")

            # Snapshot live scope.in files into staging/contract-<id>/ and backups/contract-<id>/
            stage_dir = self.staging_root.joinpath(f"contract-{cid}")
            backup_dir = self.backups_root.joinpath(f"contract-{cid}")
            if stage_dir.exists():
                shutil.rmtree(stage_dir)
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            stage_dir.mkdir(parents=True, exist_ok=True)
            backup_dir.mkdir(parents=True, exist_ok=True)

            live_snapshot: dict[str, dict[str, Any]] = {}
            existing_in_files = self._collect_scope_in_files(contract["scope"]["in"])
            for rel in existing_in_files:
                src_file = self.root.joinpath(*rel.split("/"))
                digest = _sha256_file(src_file)
                lines_cnt = len(src_file.read_text(encoding="utf-8", errors="replace").splitlines())
                live_snapshot[rel] = {"exists": True, "sha256": digest, "lines": lines_cnt}
                st_target = stage_dir.joinpath(*rel.split("/"))
                bk_target = backup_dir.joinpath(*rel.split("/"))
                st_target.parent.mkdir(parents=True, exist_ok=True)
                bk_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, st_target)
                shutil.copy2(src_file, bk_target)
            for sin in contract["scope"]["in"]:
                if not sin.endswith("/"):
                    live_snapshot.setdefault(sin, {"exists": False, "sha256": None, "lines": 0})
                    stage_dir.joinpath(*sin.split("/")).parent.mkdir(parents=True, exist_ok=True)

            lease_token = secrets.token_urlsafe(32)
            lease_hash = _sha256_bytes(lease_token.encode("utf-8"))

            db.execute(
                """
                INSERT INTO ssd_contracts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)
                """,
                (
                    cid,
                    contract["idempotency_key"],
                    "LOCKED",
                    contract["proposer_agent"],
                    contract["profile"],
                    contract["on_fail"],
                    contract["ttl_ms"],
                    lease_hash,
                    now_ms,
                    now_ms,
                    now_ms,
                    json.dumps(contract, ensure_ascii=False, sort_keys=True),
                    json.dumps(live_snapshot, ensure_ascii=False, sort_keys=True),
                ),
            )
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (cid, "PROPOSED", "LOCKED", "LACA_Verifier", None, "schema, scope, and tool-mask verified", now_ms),
            )

        smap = self._read_staging_map()
        smap["contracts"][cid] = {
            "staging_dir": stage_dir.relative_to(self.root).as_posix(),
            "backup_dir": backup_dir.relative_to(self.root).as_posix(),
            "locked_at_ms": now_ms,
        }
        self._write_staging_map(smap)
        self._apply_windows_contract_acl(stage_dir)
        self.export_context_projection(cid)
        return {
            "status": "PASS",
            "contract_id": cid,
            "state": "LOCKED",
            "lease_token": lease_token,
            "staging_dir": str(stage_dir),
            "backup_dir": str(backup_dir),
            "context_projection": str(self.context_projection_path),
        }

    def start_execution(self, contract_id: str, *, lease_token: str) -> dict[str, Any]:
        """Agent transition LOCKED -> EXECUTING using its capability lease_token."""
        supplied_hash = _sha256_bytes(lease_token.encode("utf-8"))
        now_ms = _now_ms()
        with self._sqlite(self.coord_db) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM ssd_contracts WHERE contract_id=?", (contract_id,)).fetchone()
            if row is None:
                raise ValueError(f"unknown contract_id: {contract_id}")
            if row["state"] != "LOCKED":
                raise ValueError(f"contract must be LOCKED to start execution (current={row['state']})")
            if not row["lease_hash"] or not secrets.compare_digest(supplied_hash, row["lease_hash"]):
                raise PermissionError("invalid contract lease_token")
            if row["locked_at_ms"] and now_ms - int(row["locked_at_ms"]) > int(row["ttl_ms"]):
                raise PermissionError("contract TTL expired before execution start")
            db.execute(
                "UPDATE ssd_contracts SET state='EXECUTING', updated_at_ms=? WHERE contract_id=?",
                (now_ms, contract_id),
            )
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (contract_id, "LOCKED", "EXECUTING", row["proposer_agent"], None, "agent execution started in staging", now_ms),
            )
        st_dir = self.staging_root.joinpath(f"contract-{contract_id}")
        if st_dir.is_dir():
            _atomic_json_write(st_dir.joinpath("START.json"), {
                "schema": "ssd-start-v1",
                "contract_id": contract_id,
                "started_at_ms": now_ms,
                "agent_id": row["proposer_agent"],
                "lease_token_sha256": f"sha256:{supplied_hash}",
            })
        self.export_context_projection(contract_id)
        return {
            "status": "PASS",
            "contract_id": contract_id,
            "state": "EXECUTING",
            "staging_dir": str(st_dir),
        }

    def cancel_or_deny(self, contract_id: str, *, action: str = "cancel", reason: str = "", admin_credential: str | None = None) -> dict[str, Any]:
        verify_operator_admin_token(
            self.root,
            action=f"ssd_contract_{action}",
            detail=reason or action,
            contract_id=contract_id,
            credential=admin_credential,
        )
        target_state = "CANCELLED" if action == "cancel" else "REJECTED"
        now_ms = _now_ms()
        with self._sqlite(self.coord_db) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM ssd_contracts WHERE contract_id=?", (contract_id,)).fetchone()
            if row is None:
                raise ValueError(f"unknown contract_id: {contract_id}")
            prev = row["state"]
            if prev in TERMINAL_STATES:
                raise ValueError(f"contract already in terminal state: {prev}")
            db.execute(
                "UPDATE ssd_contracts SET state=?, updated_at_ms=? WHERE contract_id=?",
                (target_state, now_ms, contract_id),
            )
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (contract_id, prev, target_state, "operator_admin", None, reason or action, now_ms),
            )
        self.export_context_projection(contract_id)
        return {"status": "PASS", "contract_id": contract_id, "previous_state": prev, "state": target_state}

    def revert(
        self,
        contract_id: str,
        *,
        reason: str,
        evidence_sha256: str,
        admin_credential: str | None = None,
        _internal_verifier: bool = False,
    ) -> dict[str, Any]:
        """Deterministic auto-revert from backups/contract-<id>/ with hash integrity verification."""
        if not _internal_verifier:
            verify_operator_admin_token(
                self.root,
                action="ssd_contract_revert",
                detail=reason,
                contract_id=contract_id,
                credential=admin_credential,
            )
        now_ms = _now_ms()
        with self._sqlite(self.coord_db) as db:
            row = db.execute("SELECT * FROM ssd_contracts WHERE contract_id=?", (contract_id,)).fetchone()
            if row is None:
                raise ValueError(f"unknown contract_id: {contract_id}")
            prev_state = row["state"]
            contract = json.loads(row["contract_json"])
            live_snapshot = json.loads(row["baseline_live_json"])

        backup_dir = self.backups_root.joinpath(f"contract-{contract_id}")
        stage_dir = self.staging_root.joinpath(f"contract-{contract_id}")

        # 1. Verify every backup file matches baseline_live_json before restoring
        corrupted: list[str] = []
        for rel, meta in sorted(live_snapshot.items()):
            if meta.get("exists"):
                bk_file = backup_dir.joinpath(*rel.split("/"))
                if not bk_file.is_file() or _sha256_file(bk_file) != meta["sha256"]:
                    corrupted.append(rel)

        revert_id = "rev:" + uuid.uuid4().hex[:16]
        op_id = f"OP-REV-{contract_id}"
        if corrupted:
            with self._sqlite(self.cont_db) as cdb:
                cdb.execute(
                    "INSERT INTO ssd_reverts VALUES(?,?,?,?,?,?,?,?)",
                    (revert_id, contract_id, op_id, reason, evidence_sha256, "REVERTED_PARTIAL_HALT", json.dumps({"corrupted_backups": corrupted}), now_ms),
                )
            with self._sqlite(self.coord_db) as db:
                db.execute("UPDATE ssd_contracts SET state='BLOCKED', updated_at_ms=? WHERE contract_id=?", (now_ms, contract_id))
                db.execute(
                    "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                    (contract_id, prev_state, "BLOCKED", "LACA_Verifier", evidence_sha256, f"REVERTED_PARTIAL_HALT: corrupted backups {corrupted}", now_ms),
                )
            self.export_context_projection(contract_id)
            return {
                "status": "HALT",
                "revert_status": "REVERTED_PARTIAL",
                "contract_id": contract_id,
                "corrupted_backups": corrupted,
            }

        restored: dict[str, str | None] = {}
        for rel, meta in sorted(live_snapshot.items()):
            live_target = self.root.joinpath(*rel.split("/"))
            if meta.get("exists"):
                bk_file = backup_dir.joinpath(*rel.split("/"))
                live_target.parent.mkdir(parents=True, exist_ok=True)
                tmp_target = live_target.with_name(f".{live_target.name}.ssd_rev.tmp")
                shutil.copy2(bk_file, tmp_target)
                os.replace(tmp_target, live_target)
                restored[rel] = _sha256_file(live_target)
            else:
                if live_target.is_file():
                    live_target.unlink()
                restored[rel] = None

        # Also clean any extra untracked files created inside stage_dir by resetting stage_dir to backup
        if stage_dir.exists():
            shutil.rmtree(stage_dir)
        stage_dir.mkdir(parents=True, exist_ok=True)
        for rel, meta in sorted(live_snapshot.items()):
            if meta.get("exists"):
                st_file = stage_dir.joinpath(*rel.split("/"))
                st_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_dir.joinpath(*rel.split("/")), st_file)

        with self._sqlite(self.cont_db) as cdb:
            cdb.execute(
                "INSERT INTO ssd_reverts VALUES(?,?,?,?,?,?,?,?)",
                (revert_id, contract_id, op_id, reason, evidence_sha256, "REVERTED", json.dumps(restored, sort_keys=True), now_ms),
            )
        with self._sqlite(self.coord_db) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE ssd_contracts SET state='BLOCKED', updated_at_ms=? WHERE contract_id=?", (now_ms, contract_id))
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (contract_id, prev_state, "REVERTING", "LACA_Verifier", evidence_sha256, reason, now_ms),
            )
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (contract_id, "REVERTING", "REVERTED", "LACA_Verifier", evidence_sha256, "backups verified and restored", now_ms),
            )
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (contract_id, "REVERTED", "BLOCKED", "LACA_Verifier", evidence_sha256, "auto-blocked after revert", now_ms),
            )
        self.export_context_projection(contract_id)
        return {
            "status": "REVERTED",
            "contract_id": contract_id,
            "state": "BLOCKED",
            "revert_id": revert_id,
            "restored": restored,
        }

    def _build_verify_overlay(self, stage_dir: Path, overlay_dir: Path) -> list[str]:
        """Populate an isolated verification tree combining clean live files + staged edits."""
        excluded_top = {"AI_STATE", "AI_OUT", "staging", "backups", ".git", "__pycache__"}
        for item in self.root.iterdir():
            if item.name in excluded_top:
                continue
            dest = overlay_dir.joinpath(item.name)
            if item.is_dir():
                shutil.copytree(item, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif item.is_file():
                shutil.copy2(item, dest)

        staged_files: list[str] = []
        if stage_dir.is_dir():
            for child in sorted(stage_dir.rglob("*")):
                if child.is_file() and "__pycache__" not in child.parts and child.suffix != ".pyc":
                    rel = child.relative_to(stage_dir).as_posix()
                    if rel in SSD_MARKER_FILES:
                        continue
                    staged_files.append(rel)
                    dest = overlay_dir.joinpath(*rel.split("/"))
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(child, dest)
        return staged_files

    def verify(
        self,
        contract_id: str,
        *,
        admin_credential: str | None = None,
    ) -> dict[str, Any]:
        """Verifier-only deterministic acceptance gate (requires LACA_COORD_ADMIN_TOKEN)."""
        verify_operator_admin_token(
            self.root,
            action="ssd_verifier_run",
            detail=f"verify {contract_id}",
            contract_id=contract_id,
            credential=admin_credential,
        )
        started_ms = _now_ms()
        with self._sqlite(self.coord_db) as db:
            row = db.execute("SELECT * FROM ssd_contracts WHERE contract_id=?", (contract_id,)).fetchone()
            if row is None:
                raise ValueError(f"unknown contract_id: {contract_id}")
            if row["state"] not in {"EXECUTING", "LOCKED"}:
                raise ValueError(f"contract {contract_id} cannot be verified in state {row['state']}")
            prev_state = row["state"]
            contract = json.loads(row["contract_json"])
            live_snapshot = json.loads(row["baseline_live_json"])
            locked_at_ms = int(row["locked_at_ms"] or row["created_at_ms"])

        stage_dir = self.staging_root.joinpath(f"contract-{contract_id}")
        econ = TokenEconomizer(self.root, self.econ_db)
        scope_key = contract["idempotency_key"]
        expected_lease_sha = f"sha256:{row['lease_hash']}" if row["lease_hash"] else ""

        start_marker = stage_dir.joinpath("START.json")
        if prev_state == "LOCKED" and start_marker.is_file():
            try:
                st_meta = json.loads(start_marker.read_text(encoding="utf-8"))
                if st_meta.get("lease_token_sha256") == expected_lease_sha:
                    with self._sqlite(self.coord_db) as db:
                        db.execute("UPDATE ssd_contracts SET state='EXECUTING', updated_at_ms=? WHERE contract_id=?", (started_ms, contract_id))
                        db.execute(
                            "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                            (contract_id, "LOCKED", "EXECUTING", str(st_meta.get("agent_id") or contract["proposer_agent"]), None, "ingested START.json from staging", started_ms),
                        )
                    prev_state = "EXECUTING"
            except (OSError, ValueError, TypeError):
                pass

        abort_marker = stage_dir.joinpath("ABORT.json")
        if abort_marker.is_file():
            try:
                ab_meta = json.loads(abort_marker.read_text(encoding="utf-8"))
                ab_reason = f"agent_aborted:{ab_meta.get('reason', 'unspecified')}"
            except (OSError, ValueError, TypeError):
                ab_reason = "agent_aborted:malformed_abort_json"
            ab_sha = _sha256_file(abort_marker)
            if contract["on_fail"] == "revert_and_block":
                rev_rep = self.revert(contract_id, reason=ab_reason, evidence_sha256=ab_sha, _internal_verifier=True)
                self.export_context_projection(contract_id)
                return {
                    "status": "FAIL",
                    "verdict": "ABORTED",
                    "contract_id": contract_id,
                    "state": "BLOCKED",
                    "on_fail_applied": "revert_and_block",
                    "revert": rev_rep,
                    "abort_reason": ab_reason,
                }
            with self._sqlite(self.coord_db) as db:
                db.execute("UPDATE ssd_contracts SET state='BLOCKED', updated_at_ms=? WHERE contract_id=?", (started_ms, contract_id))
                db.execute(
                    "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                    (contract_id, prev_state, "BLOCKED", "LACA_Verifier", ab_sha, ab_reason, started_ms),
                )
            self.export_context_projection(contract_id)
            return {
                "status": "FAIL",
                "verdict": "ABORTED",
                "contract_id": contract_id,
                "state": "BLOCKED",
                "on_fail_applied": contract["on_fail"],
                "abort_reason": ab_reason,
            }

        # 0. Check TTL expiry
        ttl_expired = (started_ms - locked_at_ms) > int(contract["ttl_ms"])

        # 1. Inspect live scope.out for unauthorized direct modifications
        scope_out_violations: list[str] = []
        baseline_out: dict[str, str] = contract["scope"]["baseline"]
        for rel_out, expected_sha in sorted(baseline_out.items()):
            live_file = self.root.joinpath(*rel_out.split("/"))
            if not live_file.is_file() or _sha256_file(live_file) != expected_sha:
                scope_out_violations.append(f"live_modified_or_missing:{rel_out}")
        # Also detect newly dropped files inside scope.out folders
        for sout in contract["scope"]["out"]:
            out_target = self.root.joinpath(*sout.rstrip("/").split("/"))
            if out_target.is_dir():
                for child in sorted(out_target.rglob("*")):
                    if child.is_file() and "__pycache__" not in child.parts and child.suffix != ".pyc":
                        rel_c = child.relative_to(self.root).as_posix()
                        if rel_c not in baseline_out:
                            scope_out_violations.append(f"unexpected_new_file_in_scope_out:{rel_c}")

        # 2. Inspect staged files against scope.in, max_files_touched, and max_lines_changed
        scope_in_violations: list[str] = []
        changed_staged_files: list[str] = []
        total_lines_changed = 0

        done_marker = stage_dir.joinpath("DONE.json")
        if done_marker.is_file():
            try:
                done_meta = json.loads(done_marker.read_text(encoding="utf-8"))
                if done_meta.get("contract_id") != contract_id:
                    scope_in_violations.append("done_json_contract_id_mismatch")
                if expected_lease_sha and done_meta.get("lease_token_sha256") != expected_lease_sha:
                    scope_in_violations.append("done_json_lease_hash_mismatch")
                stage_prefix = f"staging/contract-{contract_id}/"
                for entry in done_meta.get("files_modified", []):
                    raw_p = str(entry.get("path") or "").replace("\\", "/")
                    rel_p = raw_p[len(stage_prefix):] if raw_p.startswith(stage_prefix) else raw_p.lstrip("/")
                    claimed_sha = str(entry.get("sha256") or "").removeprefix("sha256:").lower()
                    st_f = stage_dir.joinpath(*rel_p.split("/"))
                    if not st_f.is_file() or _sha256_file(st_f) != claimed_sha:
                        scope_in_violations.append(f"staging_done_hash_mismatch:{rel_p}")
            except (OSError, ValueError, TypeError, AttributeError):
                scope_in_violations.append("malformed_done_json")

        if stage_dir.is_dir():
            for child in sorted(stage_dir.rglob("*")):
                if not child.is_file() or "__pycache__" in child.parts or child.suffix == ".pyc":
                    continue
                rel = child.relative_to(stage_dir).as_posix()
                if rel in SSD_MARKER_FILES:
                    continue
                if _path_matches_prefixes(rel, contract["scope"]["out"]):
                    scope_out_violations.append(f"staged_forbidden_scope_out:{rel}")
                if not _path_matches_prefixes(rel, contract["scope"]["in"]):
                    scope_in_violations.append(f"staged_outside_scope_in:{rel}")
                st_hash = _sha256_file(child)
                base_info = live_snapshot.get(rel)
                if base_info is None or not base_info.get("exists") or base_info.get("sha256") != st_hash:
                    changed_staged_files.append(rel)
                    new_lines = len(child.read_text(encoding="utf-8", errors="replace").splitlines())
                    old_lines = int(base_info.get("lines", 0)) if base_info else 0
                    total_lines_changed += abs(new_lines - old_lines) if base_info and base_info.get("exists") else max(1, new_lines)
                    if new_lines == old_lines and base_info and base_info.get("exists"):
                        total_lines_changed += 1

        if len(changed_staged_files) > int(contract["scope"]["max_files_touched"]):
            scope_in_violations.append(
                f"max_files_touched_exceeded:{len(changed_staged_files)}>{contract['scope']['max_files_touched']}"
            )
        if total_lines_changed > int(contract["scope"]["max_lines_changed"]):
            scope_in_violations.append(
                f"max_lines_changed_exceeded:{total_lines_changed}>{contract['scope']['max_lines_changed']}"
            )

        # Also check if live scope.in was modified directly bypassing staging
        for rel, base_info in sorted(live_snapshot.items()):
            live_f = self.root.joinpath(*rel.split("/"))
            if base_info.get("exists"):
                if not live_f.is_file() or _sha256_file(live_f) != base_info["sha256"]:
                    scope_in_violations.append(f"direct_live_write_bypassed_staging:{rel}")
            elif live_f.exists():
                scope_in_violations.append(f"direct_live_create_bypassed_staging:{rel}")

        acceptance_results: list[dict[str, Any]] = []
        loop_updates: list[dict[str, Any]] = []
        promised_results: list[dict[str, Any]] = []
        force_halt_revert = False

        with tempfile.TemporaryDirectory(prefix="laca_ssd_verify_") as tmp_overlay:
            overlay_root = Path(tmp_overlay).resolve()
            self._build_verify_overlay(stage_dir, overlay_root)

            for idx, item in enumerate(contract["acceptance"]):
                step_start = _now_ms()
                if item["kind"] == "command":
                    workdir = overlay_root if item["cwd"] == "." else overlay_root.joinpath(*item["cwd"].split("/"))
                    run_env = os.environ.copy()
                    run_env.update(item.get("env") or {})
                    # Ensure admin token is NEVER leaked into acceptance subprocesses
                    run_env.pop("LACA_COORD_ADMIN_TOKEN", None)
                    timeout_sec = max(1, int(item["expect"]["timeout_ms"]) // 1000)
                    cmd_list = [sys.executable if (i == 0 and tok in {"python", "python3"}) else tok for i, tok in enumerate(item["cmd"])]
                    try:
                        proc = subprocess.run(
                            cmd_list,
                            cwd=workdir,
                            env=run_env,
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            timeout=timeout_sec,
                            check=False,
                        )
                        rc = int(proc.returncode)
                        out_sha = _sha256_bytes(proc.stdout)
                        err_sha = _sha256_bytes(proc.stderr)
                        timed_out = False
                    except subprocess.TimeoutExpired as exc:
                        rc = 124
                        out_sha = _sha256_bytes(exc.stdout or b"")
                        err_sha = _sha256_bytes(exc.stderr or b"timeout")
                        timed_out = True
                    wall_ms = max(0, _now_ms() - step_start)
                    passed = (not timed_out) and (rc == int(item["expect"]["exit_code"]))

                    # Check that acceptance command itself did not mutate scope.out inside overlay
                    for rel_out, expected_sha in sorted(baseline_out.items()):
                        ov_f = overlay_root.joinpath(*rel_out.split("/"))
                        if not ov_f.is_file() or _sha256_file(ov_f) != expected_sha:
                            passed = False
                            scope_out_violations.append(f"mutated_during_acceptance:{rel_out}")

                    loop_rep = econ.record_acceptance_outcome(
                        contract_key=scope_key,
                        acceptance_idx=idx,
                        scope=",".join(contract["scope"]["in"])[:140],
                        passed=passed,
                        evidence_sha256=err_sha,
                    )
                    loop_updates.append(loop_rep)
                    if loop_rep["action"] == LOOP_HALT:
                        force_halt_revert = True

                    acceptance_results.append({
                        "id": item["id"],
                        "kind": "command",
                        "exit_code": rc,
                        "expected_exit_code": int(item["expect"]["exit_code"]),
                        "timed_out": timed_out,
                        "passed": passed,
                        "stdout_sha256": f"sha256:{out_sha}",
                        "stderr_sha256": f"sha256:{err_sha}",
                        "wall_ms": wall_ms,
                        "acceptance_loop_streak": loop_rep["streak"],
                        "acceptance_loop_action": loop_rep["action"],
                    })
                else:
                    chk = item["check"]
                    passed = True
                    detail = "ok"
                    if chk == "hash_unchanged":
                        for pref in item["paths"]:
                            for rel_out, expected_sha in sorted(baseline_out.items()):
                                if _path_matches_prefixes(rel_out, [pref]):
                                    ov_f = overlay_root.joinpath(*rel_out.split("/"))
                                    live_f = self.root.joinpath(*rel_out.split("/"))
                                    if (not ov_f.is_file() or _sha256_file(ov_f) != expected_sha
                                            or not live_f.is_file() or _sha256_file(live_f) != expected_sha):
                                        passed = False
                                        detail = f"hash_mismatch:{rel_out}"
                                        break
                    elif chk == "modified_files_subset_of":
                        bad = [f for f in changed_staged_files if not _path_matches_prefixes(f, contract["scope"]["in"])]
                        if bad or scope_in_violations:
                            passed = False
                            detail = f"outside_subset:{bad or scope_in_violations}"
                    wall_ms = max(0, _now_ms() - step_start)
                    loop_rep = econ.record_acceptance_outcome(
                        contract_key=scope_key,
                        acceptance_idx=idx,
                        scope=",".join(contract["scope"]["in"])[:140],
                        passed=passed,
                        evidence_sha256=_sha256_bytes(detail.encode("utf-8")),
                    )
                    loop_updates.append(loop_rep)
                    if loop_rep["action"] == LOOP_HALT:
                        force_halt_revert = True
                    acceptance_results.append({
                        "id": item["id"],
                        "kind": "check",
                        "check": chk,
                        "passed": passed,
                        "detail": detail,
                        "wall_ms": wall_ms,
                        "acceptance_loop_streak": loop_rep["streak"],
                        "acceptance_loop_action": loop_rep["action"],
                    })

            # 3. Verify promised_outputs inside overlay
            for po in contract["promised_outputs"]:
                po_file = overlay_root.joinpath(*po["path"].split("/"))
                exists = po_file.is_file()
                digest = _sha256_file(po_file) if exists else None
                expected_po = str(po["sha256"]).removeprefix("sha256:").lower() if po.get("sha256") else None
                po_ok = (exists if po["must_exist"] else True) and (expected_po is None or digest == expected_po)
                promised_results.append({
                    "path": po["path"],
                    "exists": exists,
                    "sha256": f"sha256:{digest}" if digest else None,
                    "passed": po_ok,
                })
                # Copy promised build outputs back on full PASS if within scope.in or promised_outputs
                if po_ok and exists:
                    po["_overlay_bytes"] = po_file.read_bytes()

        finished_ms = _now_ms()
        all_acc_passed = (
            (not ttl_expired)
            and (not scope_out_violations)
            and (not scope_in_violations)
            and all(r["passed"] for r in acceptance_results)
            and all(p["passed"] for p in promised_results)
        )

        try:
            verifier_user = getpass.getuser()
        except Exception:
            verifier_user = "LACA_Verifier"

        evidence_core = {
            "contract_id": contract_id,
            "verifier_user": verifier_user,
            "verifier_pid": os.getpid(),
            "verifier_started_ms": started_ms,
            "verifier_finished_ms": finished_ms,
            "ttl_expired": ttl_expired,
            "changed_staged_files": changed_staged_files,
            "total_lines_changed": total_lines_changed,
            "acceptance_results": acceptance_results,
            "promised_outputs": [{k: v for k, v in p.items() if k != "_overlay_bytes"} for p in promised_results],
            "scope_out_violations": sorted(set(scope_out_violations)),
            "scope_in_violations": sorted(set(scope_in_violations)),
        }
        evidence_sha = _sha256_bytes(_canonical_bytes(evidence_core))
        evidence = {**evidence_core, "evidence_sha256": f"sha256:{evidence_sha}"}

        run_id = "vrun:" + uuid.uuid4().hex[:16]
        verdict = "PASS" if all_acc_passed else "FAIL"

        with self._sqlite(self.coord_db) as db:
            db.execute(
                "INSERT INTO ssd_verifier_runs VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    contract_id,
                    verifier_user,
                    os.getpid(),
                    started_ms,
                    finished_ms,
                    verdict,
                    evidence_sha,
                    json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                ),
            )

        if all_acc_passed:
            # Atomically promote staged files (and promised outputs) into live project root
            promoted: dict[str, str] = {}
            for rel in changed_staged_files:
                st_file = stage_dir.joinpath(*rel.split("/"))
                live_target = self.root.joinpath(*rel.split("/"))
                live_target.parent.mkdir(parents=True, exist_ok=True)
                tmp_target = live_target.with_name(f".{live_target.name}.ssd_commit.tmp")
                shutil.copy2(st_file, tmp_target)
                os.replace(tmp_target, live_target)
                promoted[rel] = _sha256_file(live_target)
            for po in contract["promised_outputs"]:
                if "_overlay_bytes" in po:
                    po_target = self.root.joinpath(*po["path"].split("/"))
                    po_target.parent.mkdir(parents=True, exist_ok=True)
                    po_target.write_bytes(po.pop("_overlay_bytes"))
                    promoted[po["path"]] = _sha256_file(po_target)

            with self._sqlite(self.coord_db) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "UPDATE ssd_contracts SET state='COMMITTED', updated_at_ms=?, evidence_json=? WHERE contract_id=?",
                    (finished_ms, json.dumps(evidence, ensure_ascii=False, sort_keys=True), contract_id),
                )
                db.execute(
                    "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                    (contract_id, prev_state, "COMMITTED", verifier_user, evidence_sha, "all acceptance checks and scope boundaries passed", finished_ms),
                )
            self.export_context_projection(contract_id)
            return {
                "status": "PASS",
                "verdict": "PASS",
                "contract_id": contract_id,
                "state": "COMMITTED",
                "promoted_files": promoted,
                "evidence": evidence,
            }

        # FAIL handling: streak>=3 forces revert_and_block regardless of on_fail
        effective_on_fail = "revert_and_block" if (force_halt_revert or ttl_expired) else contract["on_fail"]
        with self._sqlite(self.coord_db) as db:
            db.execute(
                "UPDATE ssd_contracts SET evidence_json=?, updated_at_ms=? WHERE contract_id=?",
                (json.dumps(evidence, ensure_ascii=False, sort_keys=True), finished_ms, contract_id),
            )
        if effective_on_fail == "revert_and_block":
            fail_reason = "ttl_expired" if ttl_expired else ("acceptance_loop_halt" if force_halt_revert else "acceptance_or_scope_failed")
            rev_report = self.revert(
                contract_id,
                reason=fail_reason,
                evidence_sha256=evidence_sha,
                _internal_verifier=True,
            )
            return {
                "status": "FAIL",
                "verdict": "FAIL",
                "contract_id": contract_id,
                "state": "BLOCKED",
                "on_fail_applied": "revert_and_block",
                "revert": rev_report,
                "evidence": evidence,
            }

        # block_only or ask_admin
        with self._sqlite(self.coord_db) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE ssd_contracts SET state='BLOCKED', updated_at_ms=? WHERE contract_id=?", (finished_ms, contract_id))
            db.execute(
                "INSERT INTO ssd_gates(contract_id,from_state,to_state,actor,evidence_sha256,detail,ts_ms) VALUES(?,?,?,?,?,?,?)",
                (contract_id, prev_state, "BLOCKED", verifier_user, evidence_sha, f"FAIL ({effective_on_fail})", finished_ms),
            )
        self.export_context_projection(contract_id)
        return {
            "status": "FAIL",
            "verdict": "FAIL",
            "contract_id": contract_id,
            "state": "BLOCKED",
            "on_fail_applied": effective_on_fail,
            "evidence": evidence,
        }

    def status(self, contract_id: str | None = None) -> dict[str, Any]:
        with self._sqlite(self.coord_db) as db:
            if contract_id:
                row = db.execute("SELECT * FROM ssd_contracts WHERE contract_id=?", (contract_id,)).fetchone()
                if row is None:
                    raise ValueError(f"unknown contract_id: {contract_id}")
                gates = [dict(r) for r in db.execute("SELECT * FROM ssd_gates WHERE contract_id=? ORDER BY seq", (contract_id,))]
                return {
                    "status": "PASS",
                    "contract_id": row["contract_id"],
                    "idempotency_key": row["idempotency_key"],
                    "state": row["state"],
                    "proposer_agent": row["proposer_agent"],
                    "profile": row["profile"],
                    "on_fail": row["on_fail"],
                    "ttl_ms": int(row["ttl_ms"]),
                    "gates": gates,
                    "evidence": json.loads(row["evidence_json"]) if row["evidence_json"] else None,
                }
            rows = db.execute(
                "SELECT contract_id, idempotency_key, state, proposer_agent, profile, on_fail, updated_at_ms FROM ssd_contracts ORDER BY created_at_ms DESC LIMIT 100"
            ).fetchall()
            audits = db.execute("SELECT COUNT(*) AS c FROM ssd_admin_audit").fetchone()["c"]
        with self._sqlite(self.cont_db) as cdb:
            rev_count = cdb.execute("SELECT COUNT(*) AS c FROM ssd_reverts").fetchone()["c"]
        counts: dict[str, int] = {}
        contracts_out = []
        for r in rows:
            counts[r["state"]] = counts.get(r["state"], 0) + 1
            contracts_out.append(dict(r))
        return {
            "status": "PASS",
            "contract_count": len(contracts_out),
            "counts_by_state": counts,
            "revert_count": int(rev_count),
            "admin_audit_events": int(audits),
            "contracts": contracts_out,
        }


# ─── Zero-SQLite Agent Adapter Functions (run safely under LACA_Agent with AI_STATE=NOACCESS) ───

def compute_context_projection_sha256(payload: Mapping[str, Any]) -> str:
    """Compute platform-independent SHA-256 over canonical LF JSON excluding context_state_sha256."""
    base = {k: v for k, v in payload.items() if k != "context_state_sha256"}
    return _sha256_bytes(_canonical_context_bytes(base))


def agent_read_context(root: str | Path, *, check_freshness: bool = False) -> dict[str, Any]:
    """Read, canonicalize (CRLF->LF), and verify AI_OUT/context_state.json without touching SQLite."""
    root_path = Path(root).resolve()
    ctx_path = root_path.joinpath("AI_OUT", "context_state.json")
    if not ctx_path.is_file():
        code = "STALE_CONTEXT" if check_freshness else "CONTRACT_NOT_FOUND"
        raise SSDAgentError(
            code,
            "AI_OUT/context_state.json missing; ask Verifier to lock a contract or run `ssd sync-context`.",
            must_acknowledge=True,
            exit_code=13,
        )
    try:
        raw_bytes = ctx_path.read_bytes().replace(b"\r\n", b"\n")
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise SSDAgentError("STAGING_MISMATCH", f"unreadable context_state.json: {exc}", exit_code=13) from exc

    if check_freshness:
        now_ms = _now_ms()
        expires = payload.get("expires_at_ms")
        if not isinstance(expires, int) or now_ms > expires:
            raise SSDAgentError(
                "STALE_CONTEXT",
                f"context_state expired: now={now_ms} expires={expires}; ask Verifier to refresh AI_OUT/context_state.json",
                must_acknowledge=True,
                exit_code=13,
            )

    recorded = str(payload.get("context_state_sha256") or "").removeprefix("sha256:").lower()
    actual = compute_context_projection_sha256(payload)
    if not recorded or actual != recorded:
        raise SSDAgentError(
            "STAGING_MISMATCH",
            "AI_OUT/context_state.json failed SHA-256 integrity check",
            must_acknowledge=True,
            exit_code=13,
        )
    return payload


def _validate_agent_lease_and_contract(
    root_path: Path,
    contract_id: str,
    lease_token: str,
    *,
    mode: str = "start",
) -> tuple[dict[str, Any], dict[str, Any], Path, str]:
    """Shared P0-1 & P0-2 guard for `start`, `signal-done`, `abort`, and `apply-patch`."""
    ctx = agent_read_context(root_path, check_freshness=True)
    loop = ctx.get("loop_guard") or {}
    is_abort = mode == "abort"
    if loop.get("state") == "HALT" and not is_abort:
        raise SSDAgentError(
            "LOOP_GUARD_HALT",
            str(loop.get("reason") or "Loop Guard is in HALT; call `ssd abort` immediately."),
            must_acknowledge=True,
            exit_code=13,
        )

    active = ctx.get("active_contract")
    if not isinstance(active, dict) or active.get("id") != contract_id:
        raise SSDAgentError(
            "CONTRACT_NOT_FOUND",
            f"context has active_contract={(active or {}).get('id')!r}, requested={contract_id!r}",
            must_acknowledge=True,
            exit_code=13,
        )

    c_state = str(active.get("state") or "")
    rel_stage = str(active.get("staging_path") or f"staging/contract-{contract_id}")
    stage_dir = root_path.joinpath(*rel_stage.split("/")).resolve()
    has_start_marker = stage_dir.is_dir() and stage_dir.joinpath("START.json").is_file()

    if mode == "start":
        if c_state not in {"LOCKED", "EXECUTING"}:
            raise SSDAgentError(
                "INVALID_STATE",
                f"contract {contract_id} is in state {c_state!r}, expected LOCKED or EXECUTING",
                must_acknowledge=True,
                exit_code=13,
            )
    elif mode in {"signal_done", "apply_patch"}:
        # P0-2 strict rule: if Verifier already moved contract to REVERTED / BLOCKED / COMMITTED / CANCELLED / REJECTED -> INVALID_STATE (exit 13).
        # Note: in pure Zero-SQLite flow, Verifier locked the contract (state="LOCKED" in context_state.json) and Agent wrote START.json locally in staging.
        # Therefore effective EXECUTING means: c_state == "EXECUTING" OR (c_state == "LOCKED" and START.json exists in staging).
        effective_executing = (c_state == "EXECUTING") or (c_state == "LOCKED" and has_start_marker)
        if not effective_executing:
            raise SSDAgentError(
                "INVALID_STATE",
                f"contract {contract_id} is {c_state!r} (START.json={has_start_marker}), expected 'EXECUTING'; if already REVERTED/BLOCKED, do not signal again",
                must_acknowledge=True,
                exit_code=13,
            )
    elif mode == "abort":
        # Escape hatch allowed in LOCKED, EXECUTING, HALT, SIGNALED, REVERTING
        if c_state not in {"LOCKED", "EXECUTING", "HALT", "SIGNALED", "REVERTING"}:
            raise SSDAgentError(
                "INVALID_STATE",
                f"cannot abort contract {contract_id} in terminal state {c_state!r}",
                must_acknowledge=True,
                exit_code=13,
            )

    now_ms = _now_ms()
    if not is_abort and int(active.get("lease_expires_at_ms", 0)) <= now_ms:
        raise SSDAgentError("LEASE_EXPIRED", f"lease for contract {contract_id} expired", must_acknowledge=True, exit_code=13)

    expected_sha = str(active.get("lease_token_sha256") or "")
    supplied_sha = "sha256:" + _sha256_bytes(str(lease_token or "").encode("utf-8"))
    if not expected_sha or not secrets.compare_digest(supplied_sha, expected_sha):
        raise SSDAgentError("INVALID_LEASE_TOKEN", "supplied lease_token does not match active contract lease hash", exit_code=13)

    if root_path not in stage_dir.parents or not stage_dir.is_dir():
        raise SSDAgentError("STAGING_MISMATCH", f"staging directory missing: {rel_stage}", exit_code=13)
    return ctx, active, stage_dir, supplied_sha


def agent_start_contract(
    root: str | Path,
    contract_id: str,
    *,
    lease_token: str,
    agent_id: str = "laca-agent",
) -> dict[str, Any]:
    """Zero-SQLite agent start: validates fresh AI_OUT/context_state.json and writes staging/contract-<id>/START.json."""
    root_path = Path(root).resolve()
    ctx, active, stage_dir, supplied_sha = _validate_agent_lease_and_contract(
        root_path, contract_id, lease_token, mode="start"
    )
    if stage_dir.joinpath("ABORT.json").is_file():
        raise SSDAgentError("INVALID_STATE", "contract already has ABORT.json in staging", must_acknowledge=True, exit_code=13)
    now_ms = _now_ms()
    marker = {
        "schema": "ssd-start-v1",
        "contract_id": contract_id,
        "started_at_ms": now_ms,
        "agent_id": str(agent_id or "laca-agent")[:120],
        "lease_token_sha256": supplied_sha,
    }
    _atomic_json_write(stage_dir.joinpath("START.json"), marker)
    loop = ctx.get("loop_guard") or {}
    return {
        "ok": True,
        "status": "PASS",
        "contract_id": contract_id,
        "state": "EXECUTING",
        "staging_dir": str(stage_dir),
        "staging_path": active["staging_path"],
        "started_at_ms": now_ms,
        "loop_guard_state": loop.get("state", "OK"),
        "must_acknowledge_redirect": bool(loop.get("must_acknowledge_before_next_action")),
    }


def agent_signal_done(
    root: str | Path,
    contract_id: str,
    *,
    lease_token: str,
    agent_id: str = "laca-agent",
    notes: str = "",
) -> dict[str, Any]:
    """Zero-SQLite signal-done: enforces P0-1 freshness & P0-2 EXECUTING state, verifies staged hashes, writes DONE.json."""
    root_path = Path(root).resolve()
    _, active, stage_dir, supplied_sha = _validate_agent_lease_and_contract(
        root_path, contract_id, lease_token, mode="signal_done"
    )
    if not stage_dir.joinpath("START.json").is_file():
        raise SSDAgentError("INVALID_STATE", "START.json missing; run `ssd start` before `ssd signal-done`", must_acknowledge=True, exit_code=13)
    if stage_dir.joinpath("ABORT.json").is_file():
        raise SSDAgentError("INVALID_STATE", "ABORT.json already present in staging", must_acknowledge=True, exit_code=13)

    done_path = stage_dir.joinpath("DONE.json")
    stage_prefix = f"staging/contract-{contract_id}/"
    scope_in = active.get("scope_in") or []
    scope_out = active.get("scope_out") or []
    promised_set = set(active.get("promised_outputs") or [])

    if notes:
        log_path = stage_dir.joinpath("agent_reasoning.log")
        with log_path.open("a", encoding="utf-8", newline="\n") as log_f:
            log_f.write(f"[{_utc_iso()}] agent={agent_id}: {notes.strip()}\n")

    if done_path.is_file():
        try:
            existing_done = json.loads(done_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SSDAgentError("STAGING_MISMATCH", f"invalid DONE.json: {exc}", exit_code=13) from exc
        if existing_done.get("contract_id") != contract_id:
            raise SSDAgentError("STAGING_MISMATCH", "DONE.json contract_id mismatch", exit_code=13)
        for key_list in ("files_modified", "promised_outputs"):
            for entry in existing_done.get(key_list, []):
                raw_p = str(entry.get("path") or "").replace("\\", "/")
                rel = raw_p[len(stage_prefix):] if raw_p.startswith(stage_prefix) else raw_p.lstrip("/")
                if _path_matches_prefixes(rel, scope_out):
                    raise SSDAgentError("SCOPE_OUT_VIOLATION", f"forbidden scope_out path in DONE.json: {rel}", must_acknowledge=True, exit_code=13)
                if key_list == "files_modified" and not _path_matches_prefixes(rel, scope_in):
                    raise SSDAgentError("STAGING_MISMATCH", f"file outside scope_in in DONE.json: {rel}", exit_code=13)
                target_f = stage_dir.joinpath(*rel.split("/")).resolve()
                if stage_dir not in target_f.parents or not target_f.is_file():
                    raise SSDAgentError("STAGING_MISMATCH", f"declared file missing in staging: {rel}", exit_code=13)
                claimed = str(entry.get("sha256") or "").removeprefix("sha256:").lower()
                actual = _sha256_file(target_f)
                if claimed != actual:
                    raise SSDAgentError("STAGING_MISMATCH", f"SHA-256 mismatch in DONE.json for {rel}", exit_code=13)
        existing_done["lease_token_sha256"] = supplied_sha
        now_ms = _now_ms()
        existing_done.setdefault("completed_at_ms", now_ms)
        _atomic_json_write(done_path, existing_done)
        return {
            "ok": True,
            "status": "PASS",
            "contract_id": contract_id,
            "signal_received_at_ms": now_ms,
            "awaiting": "ssd verify",
        }

    files_modified: list[dict[str, str]] = []
    promised_found: list[dict[str, str]] = []
    for child in sorted(stage_dir.rglob("*")):
        if not child.is_file() or "__pycache__" in child.parts or child.suffix == ".pyc":
            continue
        rel = child.relative_to(stage_dir).as_posix()
        if rel in SSD_MARKER_FILES:
            continue
        if _path_matches_prefixes(rel, scope_out):
            raise SSDAgentError("SCOPE_OUT_VIOLATION", f"forbidden scope_out file staged: {rel}", must_acknowledge=True, exit_code=13)
        digest = _sha256_file(child)
        if rel in promised_set and not _path_matches_prefixes(rel, scope_in):
            promised_found.append({"path": f"{stage_prefix}{rel}", "sha256": f"sha256:{digest}"})
            continue
        if not _path_matches_prefixes(rel, scope_in):
            raise SSDAgentError("STAGING_MISMATCH", f"staged file outside scope_in: {rel}", exit_code=13)
        live_candidate = root_path.joinpath(*rel.split("/"))
        if (not live_candidate.is_file()) or (_sha256_file(live_candidate) != digest):
            files_modified.append({"path": f"{stage_prefix}{rel}", "sha256": f"sha256:{digest}"})

    now_ms = _now_ms()
    done_payload = {
        "schema": "ssd-done-v1",
        "contract_id": contract_id,
        "agent_id": str(agent_id or "laca-agent")[:120],
        "completed_at_ms": now_ms,
        "lease_token_sha256": supplied_sha,
        "files_modified": files_modified,
        "promised_outputs": promised_found,
        "notes": str(notes or "")[:1000],
    }
    _atomic_json_write(done_path, done_payload)
    return {
        "ok": True,
        "status": "PASS",
        "contract_id": contract_id,
        "files_modified_count": len(files_modified),
        "signal_received_at_ms": now_ms,
        "awaiting": "ssd verify",
    }


def agent_abort_contract(
    root: str | Path,
    contract_id: str,
    *,
    lease_token: str,
    reason: str = "loop_guard_halt_or_scope_abort",
    agent_id: str = "laca-agent",
) -> dict[str, Any]:
    """Zero-SQLite abort escape hatch: allowed in LOCKED, EXECUTING, HALT, SIGNALED, REVERTING."""
    root_path = Path(root).resolve()
    _, _, stage_dir, supplied_sha = _validate_agent_lease_and_contract(
        root_path, contract_id, lease_token, mode="abort"
    )
    now_ms = _now_ms()
    abort_payload = {
        "schema": "ssd-abort-v1",
        "contract_id": contract_id,
        "agent_id": str(agent_id or "laca-agent")[:120],
        "aborted_at_ms": now_ms,
        "lease_token_sha256": supplied_sha,
        "reason": str(reason or "agent_abort")[:500],
    }
    _atomic_json_write(stage_dir.joinpath("ABORT.json"), abort_payload)
    return {
        "ok": True,
        "status": "PASS",
        "contract_id": contract_id,
        "aborted_at_ms": now_ms,
        "awaiting": "ssd verify",
    }
