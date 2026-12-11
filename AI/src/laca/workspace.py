from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = 1
FEATURE_STATUSES = {
    "PROPOSED", "IMPLEMENTED", "VERIFIED", "ACCEPTED", "DEFERRED", "REJECTED", "BROKEN"
}
ARTIFACT_STATUSES = {"CREATED", "VERIFIED", "ACCEPTED", "INSTALLED", "STALE", "REJECTED"}
MANDATORY_CONTEXT_KINDS = {"passport", "accepted_spec", "blocker", "recovery", "stale_verification"}
EXCLUDED_TOP_LEVEL = {"AI", "AI_OUT", "AI_STATE", "LACA_OUT", ".git", ".hg", ".svn"}
GENERATED_HOST_FILES = {"CHANGES.md", "FEATURE_STATUS.md", "SKILL_CATALOG.md", "START_HERE.md", "NEXT.md"}


class WorkspaceError(RuntimeError):
    """Base error for explicit, machine-readable workspace failures."""


class AmbiguousProjectError(WorkspaceError):
    pass


class StaleBaseError(WorkspaceError):
    pass


class CardConflictError(WorkspaceError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _write_json(path: Path, value: Any) -> None:
    _atomic_write(path, _json_bytes(value))


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _append_jsonl(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(dict(value), ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def _exclusive_file_lock(path: Path, *, timeout: float = 30.0):
    """Small cross-process lock used only for workspace state transitions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    raise WorkspaceError(f"workspace_lock_timeout:{path}")
                time.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _slug(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-._").lower()
    return normalized or "project"


def _safe_relative(root: Path, value: str | Path) -> tuple[Path, str]:
    raw = Path(value)
    target = raw.resolve() if raw.is_absolute() else (root / raw).resolve()
    try:
        rel = target.relative_to(root).as_posix()
    except ValueError as exc:
        raise WorkspaceError(f"path_outside_project:{value}") from exc
    if not rel or rel == ".":
        raise WorkspaceError("project_root_is_not_a_file_target")
    return target, rel


def _file_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "sha256": None, "size": 0}
    if not path.is_file():
        raise WorkspaceError(f"not_a_file:{path}")
    return {"exists": True, "sha256": hash_file(path), "size": path.stat().st_size}


def _content_id(kind: str, key: str, text: str) -> str:
    return f"{kind}:{key}:{hash_bytes(text.encode('utf-8'))[:16]}"


@dataclass(frozen=True)
class ContextItem:
    kind: str
    key: str
    text: str
    mandatory: bool = False

    @property
    def content_id(self) -> str:
        return _content_id(self.kind, self.key, self.text)

    @property
    def estimated_tokens(self) -> int:
        return max(1, (len(self.text.encode("utf-8")) + 3) // 4)


class ProjectRegistry:
    """Persistent multi-project router. Project content never lives in this registry."""

    def __init__(self, home: str | Path):
        self.home = Path(home).resolve()
        self.path = self.home / "projects.json"

    def _load(self) -> dict[str, Any]:
        return _read_json(self.path, {"schema_version": SCHEMA_VERSION, "active_project_id": None, "projects": []})

    def _save(self, data: Mapping[str, Any]) -> None:
        _write_json(self.path, data)

    def register(
        self,
        root: str | Path,
        *,
        name: str | None = None,
        aliases: Sequence[str] = (),
        project_id: str | None = None,
    ) -> dict[str, Any]:
        canonical = Path(root).resolve()
        if not canonical.is_dir():
            raise WorkspaceError(f"project_root_missing:{canonical}")
        data = self._load()
        root_key = os.path.normcase(str(canonical))
        for project in data["projects"]:
            if os.path.normcase(project["root"]) == root_key:
                merged = sorted(set(project.get("aliases", [])) | {a.strip() for a in aliases if a.strip()})
                project["aliases"] = merged
                if name:
                    project["name"] = name
                project["updated_at"] = utc_now()
                self._save(data)
                return project
        digest = hash_bytes(root_key.encode("utf-8"))[:12]
        chosen_id = project_id or f"{_slug(name or canonical.name)}-{digest}"
        if any(project["project_id"] == chosen_id for project in data["projects"]):
            raise WorkspaceError(f"duplicate_project_id:{chosen_id}")
        record = {
            "project_id": chosen_id,
            "name": name or canonical.name,
            "root": str(canonical),
            "aliases": sorted({a.strip() for a in aliases if a.strip()}),
            "passport": str(canonical / "AI_STATE" / "workspace" / "passport.json"),
            "registered_at": utc_now(),
            "updated_at": utc_now(),
        }
        data["projects"].append(record)
        data["projects"].sort(key=lambda item: item["project_id"])
        self._save(data)
        ProjectWorkspace(canonical, project_id=chosen_id, project_name=record["name"]).initialize()
        return record

    def resolve(self, reference: str | None = None) -> dict[str, Any]:
        data = self._load()
        reference = reference or data.get("active_project_id")
        if not reference:
            raise WorkspaceError("no_project_reference_or_active_project")
        folded = os.path.normcase(reference)
        candidates: list[dict[str, Any]] = []
        for project in data["projects"]:
            keys = {project["project_id"], project["name"], *project.get("aliases", [])}
            if any(os.path.normcase(str(key)) == folded for key in keys):
                candidates.append(project)
                continue
            try:
                if os.path.normcase(str(Path(reference).resolve())) == os.path.normcase(project["root"]):
                    candidates.append(project)
            except OSError:
                pass
        unique = {project["project_id"]: project for project in candidates}
        if not unique:
            raise WorkspaceError(f"unknown_project:{reference}")
        if len(unique) != 1:
            raise AmbiguousProjectError(
                f"ambiguous_project:{reference}:" + ",".join(sorted(unique))
            )
        return next(iter(unique.values()))

    def use(self, reference: str) -> dict[str, Any]:
        project = self.resolve(reference)
        data = self._load()
        data["active_project_id"] = project["project_id"]
        self._save(data)
        return project

    def list_projects(self) -> dict[str, Any]:
        data = self._load()
        return {
            "status": "PASS",
            "active_project_id": data.get("active_project_id"),
            "count": len(data["projects"]),
            "projects": data["projects"],
        }


class ProjectWorkspace:
    def __init__(
        self,
        root: str | Path,
        *,
        state_dir: str | Path | None = None,
        project_id: str | None = None,
        project_name: str | None = None,
    ):
        self.root = Path(root).resolve()
        self.state_dir = Path(state_dir).resolve() if state_dir else self.root / "AI_STATE" / "workspace"
        root_key = os.path.normcase(str(self.root))
        self.meta_path = self.state_dir / "workspace.json"
        self.passport_path = self.state_dir / "passport.json"
        existing_passport = _read_json(self.passport_path, {})
        self.project_id = project_id or existing_passport.get("project_id") or f"{_slug(project_name or self.root.name)}-{hash_bytes(root_key.encode())[:12]}"
        self.project_name = project_name or existing_passport.get("name") or self.root.name

    def _workspace_lock(self):
        return _exclusive_file_lock(self.state_dir / ".workspace.lock")

    def initialize(self) -> dict[str, Any]:
        if not self.root.is_dir():
            raise WorkspaceError(f"project_root_missing:{self.root}")
        for relative in ("specs", "transactions", "sessions", "snapshots", "staging", "backups"):
            (self.state_dir / relative).mkdir(parents=True, exist_ok=True)
        if not self.meta_path.exists():
            _write_json(self.meta_path, {
                "schema_version": SCHEMA_VERSION,
                "project_id": self.project_id,
                "state_version": 1,
                "created_at": utc_now(),
                "updated_at": utc_now(),
            })
        else:
            meta = _read_json(self.meta_path, {})
            if meta.get("project_id") != self.project_id:
                raise WorkspaceError(
                    f"project_identity_mismatch:{meta.get('project_id')}!={self.project_id}"
                )
        if not self.passport_path.exists():
            _write_json(self.passport_path, {
                "schema_version": SCHEMA_VERSION,
                "project_id": self.project_id,
                "name": self.project_name,
                "root": str(self.root),
                "state_dir": str(self.state_dir),
                "created_at": utc_now(),
            })
        self._ensure_defaults()
        return self.status()

    def _ensure_defaults(self) -> None:
        defaults = {
            "features.json": {"schema_version": SCHEMA_VERSION, "features": []},
            "skills.json": {"schema_version": SCHEMA_VERSION, "profiles": []},
            "artifacts.json": {"schema_version": SCHEMA_VERSION, "artifacts": []},
            "issues.json": {"schema_version": SCHEMA_VERSION, "issues": []},
            "verification_map.json": {"schema_version": SCHEMA_VERSION, "recipes": [], "runs": []},
            "directory_policy.json": {
                "schema_version": SCHEMA_VERSION,
                "preserve_existing_layout": True,
                "preferred_roles": ["src", "docs", "tests", "reports", "releases", "firmware", "tmp", "archive"],
                "discovered": {},
            },
            "sessions.json": {"schema_version": SCHEMA_VERSION, "sessions": {}},
        }
        for name, value in defaults.items():
            path = self.state_dir / name
            if not path.exists():
                _write_json(path, value)

    def _meta(self) -> dict[str, Any]:
        return _read_json(self.meta_path, {})

    def _bump(self) -> int:
        meta = self._meta()
        meta["state_version"] = int(meta.get("state_version", 0)) + 1
        meta["updated_at"] = utc_now()
        _write_json(self.meta_path, meta)
        return meta["state_version"]

    def status(self) -> dict[str, Any]:
        meta = self._meta()
        return {
            "status": "PASS",
            "schema_version": SCHEMA_VERSION,
            "project_id": self.project_id,
            "root": str(self.root),
            "state_dir": str(self.state_dir),
            "state_version": meta.get("state_version", 0),
        }

    def _spec_dir(self, spec_id: str) -> Path:
        return self.state_dir / "specs" / _slug(spec_id)

    def list_specs(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for current in sorted((self.state_dir / "specs").glob("*/current.json")):
            result.append(_read_json(current, {}))
        return result

    def create_spec(
        self,
        spec_id: str,
        title: str,
        original_prompt: str,
        requirements: Sequence[str | Mapping[str, Any]],
        *,
        actor: str = "UNKNOWN",
    ) -> dict[str, Any]:
        folder = self._spec_dir(spec_id)
        revision_path = folder / "rev-0001.json"
        if revision_path.exists():
            raise WorkspaceError(f"spec_exists:{spec_id}")
        normalized: list[dict[str, Any]] = []
        for index, requirement in enumerate(requirements, start=1):
            item = {"text": requirement} if isinstance(requirement, str) else dict(requirement)
            item.setdefault("requirement_id", f"REQ-{index:03d}")
            item.setdefault("status", "PROPOSED")
            item.setdefault("acceptance", [])
            item.setdefault("depends_on", [])
            normalized.append(item)
        record = {
            "schema_version": SCHEMA_VERSION,
            "spec_id": _slug(spec_id),
            "revision": 1,
            "status": "DRAFT",
            "title": title,
            "original_prompt": original_prompt,
            "requirements": normalized,
            "actor": actor or "UNKNOWN",
            "reason": "initial specification",
            "created_at": utc_now(),
            "supersedes": None,
        }
        _write_json(revision_path, record)
        _write_json(folder / "current.json", record)
        self._bump()
        return record

    def revise_spec(
        self,
        spec_id: str,
        *,
        title: str | None = None,
        requirements: Sequence[str | Mapping[str, Any]] | None = None,
        actor: str = "UNKNOWN",
        reason: str,
    ) -> dict[str, Any]:
        folder = self._spec_dir(spec_id)
        previous = _read_json(folder / "current.json", None)
        if not previous:
            raise WorkspaceError(f"unknown_spec:{spec_id}")
        revision = int(previous["revision"]) + 1
        record = json.loads(json.dumps(previous))
        record.update({
            "revision": revision,
            "status": "DRAFT",
            "actor": actor or "UNKNOWN",
            "reason": reason,
            "created_at": utc_now(),
            "supersedes": previous["revision"],
        })
        if title is not None:
            record["title"] = title
        if requirements is not None:
            normalized: list[dict[str, Any]] = []
            for index, requirement in enumerate(requirements, start=1):
                item = {"text": requirement} if isinstance(requirement, str) else dict(requirement)
                item.setdefault("requirement_id", f"REQ-{index:03d}")
                item.setdefault("status", "PROPOSED")
                item.setdefault("acceptance", [])
                item.setdefault("depends_on", [])
                normalized.append(item)
            record["requirements"] = normalized
        path = folder / f"rev-{revision:04d}.json"
        if path.exists():
            raise WorkspaceError(f"immutable_revision_exists:{path.name}")
        _write_json(path, record)
        _write_json(folder / "current.json", record)
        self._bump()
        return record

    def accept_spec_revision(
        self,
        spec_id: str,
        revision: int,
        *,
        actor: str = "UNKNOWN",
        reason: str = "accepted",
    ) -> dict[str, Any]:
        folder = self._spec_dir(spec_id)
        intent_id = f"SPECINT-{uuid.uuid4().hex[:12]}"
        with self._workspace_lock():
            current = _read_json(folder / "current.json", None)
            if not current:
                raise WorkspaceError(f"unknown_spec:{spec_id}")
            intent = {
                "intent_id": intent_id,
                "spec_id": _slug(spec_id),
                "requested_revision": int(revision),
                "current_revision": int(current["revision"]),
                "actor": actor or "UNKNOWN",
                "reason": reason,
                "observed_at": utc_now(),
            }
            if int(current["revision"]) != int(revision):
                intent.update({"status": "REFUSED", "refusal_reason": "requested_revision_is_not_current"})
                _append_jsonl(self.state_dir / "spec_acceptance_intents.jsonl", intent)
                return intent
            marker = folder / f"acceptance-rev-{int(revision):04d}.json"
            if marker.exists() or current.get("status") == "ACCEPTED":
                intent.update({"status": "ALREADY_ACCEPTED", "refusal_reason": "accepted_revision_is_immutable"})
                _append_jsonl(self.state_dir / "spec_acceptance_intents.jsonl", intent)
                return {**current, "intent_id": intent_id, "already_accepted": True}
            accepted = dict(current)
            accepted.update({"status": "ACCEPTED", "accepted_at": utc_now(), "accepted_by": actor,
                             "acceptance_reason": reason, "acceptance_intent_id": intent_id})
            intent.update({"status": "ACCEPTED", "refusal_reason": None})
            _append_jsonl(self.state_dir / "spec_acceptance_intents.jsonl", intent)
            _write_json(marker, accepted)
            _write_json(folder / "current.json", accepted)
            self._bump()
            return accepted

    def accept_spec(self, spec_id: str, *, actor: str = "UNKNOWN", reason: str = "accepted") -> dict[str, Any]:
        current = _read_json(self._spec_dir(spec_id) / "current.json", None)
        if not current:
            raise WorkspaceError(f"unknown_spec:{spec_id}")
        return self.accept_spec_revision(spec_id, int(current["revision"]), actor=actor, reason=reason)

    def set_feature(
        self,
        feature_id: str,
        *,
        title: str,
        status: str,
        requirement_ids: Sequence[str] = (),
        evidence: Sequence[str] = (),
        reason: str = "",
        actor: str = "UNKNOWN",
    ) -> dict[str, Any]:
        status = status.upper()
        if status not in FEATURE_STATUSES:
            raise WorkspaceError(f"invalid_feature_status:{status}")
        path = self.state_dir / "features.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "features": []})
        existing = next((item for item in data["features"] if item["feature_id"] == feature_id), None)
        now = utc_now()
        record = {
            "feature_id": feature_id,
            "title": title,
            "status": status,
            "requirement_ids": sorted(set(requirement_ids)),
            "evidence": list(evidence),
            "reason": reason,
            "actor": actor or "UNKNOWN",
            "updated_at": now,
        }
        if existing:
            history = list(existing.get("history", []))
            history.append({
                "status": existing["status"],
                "updated_at": existing["updated_at"],
                "actor": existing.get("actor", "UNKNOWN"),
                "reason": existing.get("reason", ""),
            })
            record["created_at"] = existing.get("created_at", now)
            record["history"] = history
            data["features"][data["features"].index(existing)] = record
        else:
            record.update({"created_at": now, "history": []})
            data["features"].append(record)
        data["features"].sort(key=lambda item: item["feature_id"])
        _write_json(path, data)
        self._bump()
        self.render_feature_status()
        return record

    def render_feature_status(self) -> Path:
        data = _read_json(self.state_dir / "features.json", {"features": []})
        lines = [
            "# Feature Status",
            "",
            "Generated from the persistent feature registry. Missing evidence is not acceptance.",
            "",
            "| ID | Feature | Status | Requirements | Evidence |",
            "|---|---|---|---|---|",
        ]
        for item in data["features"]:
            evidence = ", ".join(item.get("evidence", [])) or "—"
            requirements = ", ".join(item.get("requirement_ids", [])) or "—"
            lines.append(
                f"| `{item['feature_id']}` | {item['title']} | **{item['status']}** | {requirements} | {evidence} |"
            )
        if not data["features"]:
            lines.append("| — | No features registered | — | — | — |")
        target = self.root / "FEATURE_STATUS.md"
        _atomic_write(target, ("\n".join(lines) + "\n").encode("utf-8"))
        return target

    def add_skill_profile(
        self,
        skill_id: str,
        *,
        version: str,
        scope: str,
        provenance: str,
        compatibility: Mapping[str, Any] | None = None,
        task_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if scope not in {"global", "project", "task"}:
            raise WorkspaceError(f"invalid_skill_scope:{scope}")
        metadata = dict(metadata or {})
        forbidden = {key for key in metadata if "authority" in key.casefold() or "permission" in key.casefold()}
        if forbidden:
            raise WorkspaceError("skill_profile_cannot_change_authority:" + ",".join(sorted(forbidden)))
        if scope == "task" and not task_id:
            raise WorkspaceError("task_scoped_skill_requires_task_id")
        path = self.state_dir / "skills.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "profiles": []})
        if any(item["skill_id"] == skill_id and item["version"] == version for item in data["profiles"]):
            raise WorkspaceError(f"immutable_skill_version_exists:{skill_id}:{version}")
        record = {
            "skill_id": skill_id,
            "version": version,
            "scope": scope,
            "task_id": task_id,
            "provenance": provenance,
            "compatibility": dict(compatibility or {}),
            "metadata": metadata,
            "created_at": utc_now(),
        }
        data["profiles"].append(record)
        data["profiles"].sort(key=lambda item: (item["skill_id"], item["version"]))
        _write_json(path, data)
        self._bump()
        self.render_skill_catalog()
        return record

    def render_skill_catalog(self) -> Path:
        data = _read_json(self.state_dir / "skills.json", {"profiles": []})
        lines = [
            "# Skill Catalog",
            "",
            "Profiles describe reusable procedure and compatibility only. They do not grant authority or permissions.",
            "",
        ]
        for item in data["profiles"]:
            task = f" / task `{item['task_id']}`" if item.get("task_id") else ""
            lines.extend([
                f"- `{item['skill_id']}@{item['version']}` — {item['scope']}{task}",
                f"  - provenance: `{item['provenance']}`",
                f"  - compatibility: `{json.dumps(item['compatibility'], ensure_ascii=False, sort_keys=True)}`",
            ])
        if not data["profiles"]:
            lines.append("No skill profiles registered.")
        target = self.root / "SKILL_CATALOG.md"
        _atomic_write(target, ("\n".join(lines) + "\n").encode("utf-8"))
        return target

    def discover_layout(self) -> dict[str, Any]:
        path = self.state_dir / "directory_policy.json"
        policy = _read_json(path, {})
        discovered: dict[str, list[str]] = {}
        for role in policy.get("preferred_roles", []):
            matches = [
                child.name for child in self.root.iterdir()
                if child.is_dir() and child.name.casefold() == role.casefold()
            ]
            if matches:
                discovered[role] = sorted(matches)
        policy["discovered"] = discovered
        policy["observed_at"] = utc_now()
        _write_json(path, policy)
        self._bump()
        return policy

    def register_artifact(
        self,
        artifact_id: str,
        file_path: str | Path,
        *,
        kind: str,
        status: str,
        provenance: Mapping[str, Any],
        requirement_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        status = status.upper()
        if status not in ARTIFACT_STATUSES:
            raise WorkspaceError(f"invalid_artifact_status:{status}")
        target, rel = _safe_relative(self.root, file_path)
        current = _file_state(target)
        path = self.state_dir / "artifacts.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "artifacts": []})
        record = {
            "artifact_id": artifact_id,
            "path": rel,
            "kind": kind,
            "status": status,
            "sha256": current["sha256"],
            "size": current["size"],
            "provenance": dict(provenance),
            "requirement_ids": sorted(set(requirement_ids)),
            "updated_at": utc_now(),
        }
        previous = next((item for item in data["artifacts"] if item["artifact_id"] == artifact_id), None)
        if previous:
            record["history"] = [*previous.get("history", []), previous]
            data["artifacts"][data["artifacts"].index(previous)] = record
        else:
            record["history"] = []
            data["artifacts"].append(record)
        data["artifacts"].sort(key=lambda item: item["artifact_id"])
        _write_json(path, data)
        self._bump()
        return record

    def _scan_host_files(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.root)
            if rel.as_posix() in GENERATED_HOST_FILES:
                continue
            if rel.parts and rel.parts[0].upper() in {item.upper() for item in EXCLUDED_TOP_LEVEL}:
                continue
            result[rel.as_posix()] = _file_state(path)
        return result

    def observe_changes(
        self,
        *,
        actor: str = "UNKNOWN",
        reason: str | None = None,
        task_id: str | None = None,
        spec_id: str | None = None,
        requirement_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        snapshot_path = self.state_dir / "snapshots" / "host_files.json"
        before = _read_json(snapshot_path, {"files": {}})["files"]
        after = self._scan_host_files()
        added = sorted(set(after) - set(before))
        deleted = sorted(set(before) - set(after))
        modified = sorted(path for path in set(before) & set(after) if before[path]["sha256"] != after[path]["sha256"])
        rename_pairs: list[tuple[str, str]] = []
        deleted_by_hash: dict[str, list[str]] = {}
        added_by_hash: dict[str, list[str]] = {}
        for rel in deleted:
            deleted_by_hash.setdefault(before[rel]["sha256"], []).append(rel)
        for rel in added:
            added_by_hash.setdefault(after[rel]["sha256"], []).append(rel)
        for digest in sorted(set(deleted_by_hash) & set(added_by_hash)):
            if len(deleted_by_hash[digest]) == 1 and len(added_by_hash[digest]) == 1:
                rename_pairs.append((deleted_by_hash[digest][0], added_by_hash[digest][0]))
        renamed_old = {old for old, _ in rename_pairs}
        renamed_new = {new for _, new in rename_pairs}
        common = {
            "observed_at": utc_now(),
            "actor": actor or "UNKNOWN",
            "reason": reason,
            "task_id": task_id,
            "spec_id": spec_id,
            "requirement_ids": list(requirement_ids),
            "verification": None,
            "acceptance": None,
        }
        events: list[dict[str, Any]] = []
        for old, new in rename_pairs:
            events.append({**common, "operation": "rename", "path": new, "previous_path": old,
                           "before_sha256": before[old]["sha256"], "after_sha256": after[new]["sha256"]})
        for rel in added:
            if rel not in renamed_new:
                events.append({**common, "operation": "add", "path": rel,
                               "before_sha256": None, "after_sha256": after[rel]["sha256"]})
        for rel in modified:
            events.append({**common, "operation": "modify", "path": rel,
                           "before_sha256": before[rel]["sha256"], "after_sha256": after[rel]["sha256"]})
        for rel in deleted:
            if rel not in renamed_old:
                events.append({**common, "operation": "delete", "path": rel,
                               "before_sha256": before[rel]["sha256"], "after_sha256": None})
        for event in events:
            event["change_id"] = f"CHG-{uuid.uuid4().hex[:12]}"
            _append_jsonl(self.state_dir / "changes.jsonl", event)
        _write_json(snapshot_path, {"schema_version": SCHEMA_VERSION, "observed_at": utc_now(), "files": after})
        if events:
            self._bump()
        self.render_changes()
        return {"status": "PASS", "count": len(events), "changes": events}

    def render_changes(self, limit: int = 200) -> Path:
        path = self.state_dir / "changes.jsonl"
        records = [] if not path.exists() else [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
        lines = ["# Changes", "", "Observed provenance. `UNKNOWN` means LACA did not authenticate the author.", ""]
        for item in records[-limit:]:
            previous = f" from `{item['previous_path']}`" if item.get("previous_path") else ""
            reason = item.get("reason") or "reason not recorded"
            lines.append(
                f"- `{item['change_id']}` {item['operation']} `{item['path']}`{previous} — "
                f"actor `{item.get('actor', 'UNKNOWN')}`, {reason}"
            )
        if not records:
            lines.append("No changes observed yet.")
        target = self.root / "CHANGES.md"
        _atomic_write(target, ("\n".join(lines) + "\n").encode("utf-8"))
        return target

    def add_issue(
        self,
        issue_id: str,
        title: str,
        *,
        severity: str = "medium",
        status: str = "OPEN",
        evidence: Sequence[str] = (),
    ) -> dict[str, Any]:
        path = self.state_dir / "issues.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "issues": []})
        record = {"issue_id": issue_id, "title": title, "severity": severity, "status": status.upper(),
                  "evidence": list(evidence), "updated_at": utc_now()}
        old = next((item for item in data["issues"] if item["issue_id"] == issue_id), None)
        if old:
            data["issues"][data["issues"].index(old)] = record
        else:
            data["issues"].append(record)
        _write_json(path, data)
        self._bump()
        return record

    def add_recipe(
        self,
        recipe_id: str,
        *,
        command: Sequence[str],
        inputs: Sequence[str] = (),
        outputs: Sequence[str] = (),
        description: str = "",
    ) -> dict[str, Any]:
        path = self.state_dir / "verification_map.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "recipes": [], "runs": []})
        normalized_inputs = [_safe_relative(self.root, value)[1] for value in inputs]
        normalized_outputs = [_safe_relative(self.root, value)[1] for value in outputs]
        record = {"recipe_id": recipe_id, "description": description, "command": list(command),
                  "inputs": list(dict.fromkeys(normalized_inputs)),
                  "outputs": list(dict.fromkeys(normalized_outputs)), "updated_at": utc_now()}
        old = next((item for item in data["recipes"] if item["recipe_id"] == recipe_id), None)
        if old:
            data["recipes"][data["recipes"].index(old)] = record
        else:
            data["recipes"].append(record)
        _write_json(path, data)
        self._bump()
        return record

    @staticmethod
    def _verification_path_key(relative: str) -> str:
        return os.path.normcase(str(Path(relative))).replace("\\", "/")

    def verification_graph(self) -> dict[str, Any]:
        """Return the declared file -> producer -> consumer graph without guessing dependencies."""
        data = _read_json(self.state_dir / "verification_map.json", {"recipes": []})
        files: dict[str, dict[str, Any]] = {}
        for recipe in data.get("recipes", []):
            for role, field in (("producer", "outputs"), ("consumer", "inputs")):
                for relative in recipe.get(field, []):
                    _, safe_rel = _safe_relative(self.root, relative)
                    key = self._verification_path_key(safe_rel)
                    entry = files.setdefault(key, {"path": safe_rel, "producers": [], "consumers": []})
                    bucket = entry["producers" if role == "producer" else "consumers"]
                    if recipe["recipe_id"] not in bucket:
                        bucket.append(recipe["recipe_id"])
        edges: list[dict[str, str]] = []
        gaps: list[dict[str, Any]] = []
        for entry in files.values():
            entry["producers"].sort()
            entry["consumers"].sort()
            if len(entry["producers"]) > 1:
                gaps.append({"kind": "MULTIPLE_PRODUCERS", "path": entry["path"],
                             "producers": entry["producers"]})
            for producer in entry["producers"]:
                for consumer in entry["consumers"]:
                    edges.append({"path": entry["path"], "producer": producer, "consumer": consumer})
        return {"status": "PASS" if not gaps else "PARTIAL", "files": sorted(files.values(), key=lambda x: x["path"]),
                "edges": sorted(edges, key=lambda x: (x["producer"], x["consumer"], x["path"])),
                "unverified_gaps": gaps}

    def begin_verification(
        self,
        recipe_id: str,
        *,
        environment: Mapping[str, Any] | None = None,
        command: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Snapshot declared inputs and outputs immediately before an observed execution."""
        path = self.state_dir / "verification_map.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "recipes": [], "runs": []})
        recipe = next((item for item in data.get("recipes", []) if item["recipe_id"] == recipe_id), None)
        if not recipe:
            raise WorkspaceError(f"unknown_recipe:{recipe_id}")
        attempt = {
            "attempt_id": f"ATTEMPT-{uuid.uuid4().hex[:12]}",
            "recipe_id": recipe_id,
            "status": "STARTED",
            "command": list(command if command is not None else recipe.get("command", [])),
            "environment": dict(environment or {}),
            "input_states_before": {},
            "output_states_before": {},
            "started_at": utc_now(),
        }
        for relative in recipe.get("inputs", []):
            target, safe_rel = _safe_relative(self.root, relative)
            attempt["input_states_before"][safe_rel] = _file_state(target)
        for relative in recipe.get("outputs", []):
            target, safe_rel = _safe_relative(self.root, relative)
            attempt["output_states_before"][safe_rel] = _file_state(target)
        data.setdefault("attempts", []).append(attempt)
        data["verification_schema_version"] = 2
        _write_json(path, data)
        self._bump()
        return attempt

    def record_verification(
        self,
        recipe_id: str,
        *,
        exit_code: int,
        evidence: Sequence[str] = (),
        attempt_id: str | None = None,
        observation_kind: str = "OBSERVED_EXECUTION",
        command: Sequence[str] | None = None,
        environment: Mapping[str, Any] | None = None,
        reported_status: str | None = None,
    ) -> dict[str, Any]:
        path = self.state_dir / "verification_map.json"
        data = _read_json(path, {"schema_version": SCHEMA_VERSION, "recipes": [], "runs": []})
        recipe = next((item for item in data["recipes"] if item["recipe_id"] == recipe_id), None)
        if not recipe:
            raise WorkspaceError(f"unknown_recipe:{recipe_id}")
        observation_kind = observation_kind.upper()
        if observation_kind not in {"OBSERVED_EXECUTION", "REPORTED_RESULT"}:
            raise WorkspaceError(f"invalid_observation_kind:{observation_kind}")
        attempt = None
        if attempt_id:
            attempt = next((item for item in data.get("attempts", []) if item.get("attempt_id") == attempt_id), None)
            if not attempt or attempt.get("recipe_id") != recipe_id:
                raise WorkspaceError(f"unknown_verification_attempt:{attempt_id}")
            if attempt.get("status") != "STARTED":
                raise WorkspaceError(f"verification_attempt_not_open:{attempt_id}")
        inputs: dict[str, Any] = dict((attempt or {}).get("input_states_before", {}))
        for rel in recipe.get("inputs", []):
            target, safe_rel = _safe_relative(self.root, rel)
            inputs.setdefault(safe_rel, _file_state(target))
        before_outputs = dict((attempt or {}).get("output_states_before", {}))
        outputs: dict[str, Any] = {}
        missing_after_success = False
        for rel in recipe.get("outputs", []):
            target, safe_rel = _safe_relative(self.root, rel)
            after = _file_state(target)
            before = before_outputs.get(safe_rel)
            if not after["exists"]:
                if before is not None and before.get("exists"):
                    state = "DELETED"
                else:
                    state = "MISSING_AFTER_CLAIMED_SUCCESS" if int(exit_code) == 0 else "MISSING_AFTER_FAILED_EXECUTION"
                missing_after_success = missing_after_success or int(exit_code) == 0
            elif before is None:
                state = "VERIFIED"
            elif not before.get("exists"):
                state = "VERIFIED"
            elif before.get("sha256") != after.get("sha256"):
                state = "MODIFIED"
            else:
                state = "VERIFIED"
            outputs[safe_rel] = {
                "before": before,
                "before_status": "MISSING_BEFORE" if before is not None and not before.get("exists") else
                                 ("PRESENT_BEFORE" if before is not None else "UNKNOWN"),
                "after": after,
                "state": state,
            }
        evidence_states: dict[str, Any] = {}
        for value in evidence:
            target, safe_rel = _safe_relative(self.root, value)
            evidence_states[safe_rel] = _file_state(target)
        if observation_kind == "REPORTED_RESULT":
            status = "REPORTED"
        elif int(exit_code) != 0:
            status = "FAIL"
        elif missing_after_success:
            status = "INCOMPLETE"
        else:
            status = "PASS"
        record = {
            "record_format_version": 2,
            "run_id": f"RUN-{uuid.uuid4().hex[:12]}",
            "attempt_id": attempt_id,
            "recipe_id": recipe_id,
            "observation_kind": observation_kind,
            "command": list(command if command is not None else (attempt or {}).get("command", recipe.get("command", []))),
            "environment": dict(environment if environment is not None else (attempt or {}).get("environment", {})),
            "exit_code": int(exit_code),
            "reported_status": reported_status,
            "status": status,
            "input_states": inputs,
            "output_states": outputs,
            "evidence": list(evidence),
            "evidence_states": evidence_states,
            "observed_at": utc_now(),
        }
        if attempt is not None:
            attempt["status"] = "RECORDED"
            attempt["run_id"] = record["run_id"]
            attempt["recorded_at"] = record["observed_at"]
        data["runs"].append(record)
        data["verification_schema_version"] = 2
        _write_json(path, data)
        self._bump()
        return record

    def stale_verifications(self) -> list[dict[str, Any]]:
        data = _read_json(self.state_dir / "verification_map.json", {"recipes": [], "runs": []})
        latest: dict[str, dict[str, Any]] = {}
        for run in data.get("runs", []):
            latest[run["recipe_id"]] = run
        findings: dict[str, dict[str, Any]] = {}
        for recipe in data.get("recipes", []):
            recipe_id = recipe["recipe_id"]
            run = latest.get(recipe_id)
            if run is None:
                continue
            reasons: list[dict[str, Any]] = []
            gaps: list[dict[str, Any]] = []
            if run.get("record_format_version") != 2 or "output_states" not in run:
                gaps.append({"kind": "OUTPUT_FINGERPRINT_MISSING", "detail": "legacy record is UNKNOWN, never PASS"})
            if run.get("observation_kind", "REPORTED_RESULT") != "OBSERVED_EXECUTION":
                gaps.append({"kind": "REPORTED_NOT_OBSERVED", "detail": "reported result is not execution evidence"})
            changed_inputs: list[str] = []
            changed_outputs: list[str] = []
            for rel, expected in run.get("input_states", {}).items():
                current = _file_state(self.root / rel)
                if current.get("exists") != expected.get("exists") or current.get("sha256") != expected.get("sha256"):
                    kind = "DELETED" if expected.get("exists") and not current.get("exists") else "MODIFIED"
                    changed_inputs.append(rel)
                    reasons.append({"kind": kind, "role": "input", "path": rel,
                                    "expected_sha256": expected.get("sha256"), "actual_sha256": current.get("sha256")})
            for rel in recipe.get("outputs", []):
                output = run.get("output_states", {}).get(rel)
                if not output:
                    gaps.append({"kind": "OUTPUT_FINGERPRINT_MISSING", "path": rel})
                    continue
                expected = output.get("after") or {}
                current = _file_state(self.root / rel)
                if not expected.get("exists"):
                    reasons.append({"kind": output.get("state", "MISSING_AFTER_CLAIMED_SUCCESS"),
                                    "role": "output", "path": rel})
                    changed_outputs.append(rel)
                elif not current.get("exists"):
                    reasons.append({"kind": "DELETED", "role": "output", "path": rel,
                                    "expected_sha256": expected.get("sha256"), "actual_sha256": None})
                    changed_outputs.append(rel)
                elif current.get("sha256") != expected.get("sha256"):
                    reasons.append({"kind": "MODIFIED", "role": "output", "path": rel,
                                    "expected_sha256": expected.get("sha256"), "actual_sha256": current.get("sha256")})
                    changed_outputs.append(rel)
            if run.get("status") in {"FAIL", "INCOMPLETE"}:
                reasons.append({"kind": "LAST_RUN_NOT_SUCCESSFUL", "run_status": run.get("status")})
            if reasons or gaps:
                findings[recipe_id] = {
                    "run_id": run.get("run_id"), "recipe_id": recipe_id,
                    "status": "STALE" if reasons else "UNKNOWN",
                    "changed_inputs": sorted(set(changed_inputs)),
                    "changed_outputs": sorted(set(changed_outputs)),
                    "reasons": reasons, "causal_chain": [recipe_id], "unverified_gaps": gaps,
                }
        graph = self.verification_graph()
        adjacency: dict[str, list[tuple[str, str]]] = {}
        for edge in graph["edges"]:
            adjacency.setdefault(edge["producer"], []).append((edge["consumer"], edge["path"]))
        queue = [(recipe_id, list(item["causal_chain"])) for recipe_id, item in findings.items()]
        visited: set[tuple[str, str, str]] = set()
        while queue:
            producer, chain = queue.pop(0)
            for consumer, rel in adjacency.get(producer, []):
                marker = (producer, consumer, rel)
                if marker in visited or consumer in chain:
                    continue
                visited.add(marker)
                next_chain = chain + [consumer]
                item = findings.get(consumer)
                if item is None:
                    run = latest.get(consumer)
                    item = {
                        "run_id": run.get("run_id") if run else None,
                        "recipe_id": consumer,
                        "status": "STALE" if run else "UNKNOWN",
                        "changed_inputs": [], "changed_outputs": [],
                        "reasons": [{"kind": "UPSTREAM_REVERIFY_REQUIRED", "path": rel, "producer": producer}],
                        "causal_chain": next_chain,
                        "unverified_gaps": [] if run else [{"kind": "NO_VERIFICATION_RUN", "recipe_id": consumer}],
                    }
                    findings[consumer] = item
                else:
                    reason = {"kind": "UPSTREAM_REVERIFY_REQUIRED", "path": rel, "producer": producer}
                    if reason not in item["reasons"]:
                        item["reasons"].append(reason)
                    if item.get("causal_chain") == [consumer] or len(next_chain) < len(item.get("causal_chain", next_chain)):
                        item["causal_chain"] = next_chain
                queue.append((consumer, next_chain))
        for gap in graph.get("unverified_gaps", []):
            for recipe_id in gap.get("producers", []):
                if recipe_id in findings:
                    findings[recipe_id]["unverified_gaps"].append(gap)
        return [findings[key] for key in sorted(findings)]

    def _transaction_summaries(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for path in sorted((self.state_dir / "transactions").glob("*/proposal.json")):
            proposal = _read_json(path, {})
            if proposal:
                summaries.append({
                    "transaction_id": proposal.get("transaction_id"),
                    "status": proposal.get("status"),
                    "targets": [item["path"] for item in proposal.get("changes", [])],
                })
        return summaries

    def _card_texts(self) -> dict[str, str]:
        specs = self.list_specs()
        features = _read_json(self.state_dir / "features.json", {"features": []})["features"]
        artifacts = _read_json(self.state_dir / "artifacts.json", {"artifacts": []})["artifacts"]
        issues = _read_json(self.state_dir / "issues.json", {"issues": []})["issues"]
        verification = _read_json(self.state_dir / "verification_map.json", {"recipes": []})
        stale = self.stale_verifications()
        transactions = self._transaction_summaries()
        marker = "<!-- LACA-GENERATED-CARD -->"
        start = [
            marker,
            "# Start Here",
            "",
            f"Project: **{self.project_name}** (`{self.project_id}`)",
            f"State version: `{self._meta().get('state_version', 0)}`",
            "",
            "## Canonical specifications",
            "",
        ]
        if specs:
            for spec in specs:
                start.append(f"- `{spec['spec_id']}` revision {spec['revision']} — **{spec['status']}** — {spec['title']}")
        else:
            start.append("- No specification registered.")
        start.extend(["", "## Build and verification recipes", ""])
        if verification.get("recipes"):
            for recipe in verification["recipes"]:
                command = " ".join(recipe["command"])
                start.append(f"- `{recipe['recipe_id']}`: `{command}`")
        else:
            start.append("- No recipe registered; do not invent a build command.")
        start.extend(["", "## Evidence and artifacts", ""])
        if artifacts:
            for item in artifacts:
                start.append(f"- `{item['artifact_id']}` — {item['status']} — `{item['path']}`")
        else:
            start.append("- No artifact registered.")
        start.extend(["", "## Safety boundary", "",
                      "LACA records local evidence and policy. It does not provide an OS security boundary or authenticate UNKNOWN actors."])

        next_lines = [marker, "# Next", "", "## Open work", ""]
        open_features = [item for item in features if item["status"] not in {"ACCEPTED", "REJECTED"}]
        open_issues = [item for item in issues if item["status"] not in {"CLOSED", "RESOLVED"}]
        active_tx = [item for item in transactions if item["status"] not in {"COMMITTED", "ROLLED_BACK"}]
        for item in open_features:
            next_lines.append(f"- Feature `{item['feature_id']}` — **{item['status']}** — {item['title']}")
        for item in open_issues:
            next_lines.append(f"- Issue `{item['issue_id']}` — **{item['status']}** — {item['title']}")
        for item in stale:
            reason_text = ", ".join(
                f"{reason.get('kind')}:{reason.get('path', reason.get('producer', '-'))}"
                for reason in item.get("reasons", [])
            ) or "unverified gap"
            chain = " -> ".join(item.get("causal_chain", []))
            next_lines.append(f"- Re-verify `{item['recipe_id']}` ({item['status']}): {reason_text}; causal chain: {chain}")
        for item in active_tx:
            next_lines.append(
                f"- Recover or finish transaction `{item['transaction_id']}` — **{item['status']}** — "
                f"{', '.join(item['targets'])}"
            )
        if len(next_lines) == 5:
            next_lines.append("- No tracked open work.")
        next_lines.extend(["", "## Continuation rule", "",
                           "Re-read this card after any state-version change. An interrupted transaction is not complete."])
        return {"START_HERE.md": "\n".join(start) + "\n", "NEXT.md": "\n".join(next_lines) + "\n"}

    def render_cards(self, *, force: bool = False) -> dict[str, Any]:
        card_state_path = self.state_dir / "card_state.json"
        card_state = _read_json(card_state_path, {"schema_version": SCHEMA_VERSION, "cards": {}})
        generated = self._card_texts()
        conflicts: list[str] = []
        outputs: dict[str, str] = {}
        for name, text in generated.items():
            target = self.root / name
            previous = card_state["cards"].get(name)
            if target.exists() and previous and hash_file(target) != previous.get("generated_sha256") and not force:
                candidate = self.state_dir / f"{name}.generated"
                _atomic_write(candidate, text.encode("utf-8"))
                conflicts.append(name)
                outputs[name] = str(candidate)
                continue
            if target.exists() and not previous and "<!-- LACA-GENERATED-CARD -->" not in target.read_text(encoding="utf-8", errors="replace") and not force:
                candidate = self.state_dir / f"{name}.generated"
                _atomic_write(candidate, text.encode("utf-8"))
                conflicts.append(name)
                outputs[name] = str(candidate)
                continue
            _atomic_write(target, text.encode("utf-8"))
            card_state["cards"][name] = {"generated_sha256": hash_file(target), "generated_at": utc_now()}
            outputs[name] = str(target)
        _write_json(card_state_path, card_state)
        return {"status": "CONFLICT" if conflicts else "PASS", "conflicts": conflicts, "outputs": outputs}

    def _context_items(self, session_id=None) -> list[ContextItem]:
        passport = _read_json(self.passport_path, {})
        items = [ContextItem(
            "passport", self.project_id,
            f"Project {passport.get('name')} id={self.project_id} root={self.root}", True,
        )]
        for spec in self.list_specs():
            text = f"Spec {spec['spec_id']} rev {spec['revision']} status={spec['status']}: {spec['title']}"
            for requirement in spec.get("requirements", []):
                text += f"\n- {requirement['requirement_id']} [{requirement.get('status', 'PROPOSED')}]: {requirement['text']}"
            items.append(ContextItem("accepted_spec" if spec["status"] == "ACCEPTED" else "draft_spec",
                                     spec["spec_id"], text, spec["status"] == "ACCEPTED"))
        issues = _read_json(self.state_dir / "issues.json", {"issues": []})["issues"]
        for issue in issues:
            if issue["status"] not in {"CLOSED", "RESOLVED"}:
                mandatory = issue.get("severity", "").lower() in {"high", "critical"}
                items.append(ContextItem("blocker" if mandatory else "issue", issue["issue_id"],
                                         f"Issue {issue['issue_id']} [{issue['severity']}/{issue['status']}]: {issue['title']}", mandatory))
        for stale in self.stale_verifications():
            reasons = ", ".join(reason.get("kind", "UNKNOWN") for reason in stale.get("reasons", [])) or "UNVERIFIED_GAP"
            chain = " -> ".join(stale.get("causal_chain", []))
            items.append(ContextItem("stale_verification", stale.get("run_id") or stale["recipe_id"],
                                     f"Verification {stale['recipe_id']} is {stale['status']}; reasons: {reasons}; causal chain: {chain}", True))
        for transaction in self._transaction_summaries():
            if transaction["status"] not in {"COMMITTED", "ROLLED_BACK"}:
                items.append(ContextItem("recovery", transaction["transaction_id"],
                                         f"Transaction {transaction['transaction_id']} status={transaction['status']} targets={transaction['targets']}", True))
        features = _read_json(self.state_dir / "features.json", {"features": []})["features"]
        for feature in features:
            items.append(ContextItem("feature", feature["feature_id"],
                                     f"Feature {feature['feature_id']} [{feature['status']}]: {feature['title']}"))
        from .focus import Focus
        items.extend(Focus(self).items(session_id))
        econ_db = self.state_dir.parent.joinpath("economizer.sqlite")
        if econ_db.is_file():
            try:
                from .economizer import TokenEconomizer, SKILL_ACTIVE, SKILL_WEAKENED
                econ = TokenEconomizer(self.root, econ_db)
                for alert in econ.active_loop_alerts():
                    items.append(ContextItem(
                        "blocker",
                        f"loop_guard:{alert['scope']}",
                        f"LoopGuard {alert['action']} scope={alert['scope']} streak={alert['streak_count']} "
                        f"sig={alert['error_signature'][:12]} cmd={alert['last_command']}",
                        True,
                    ))
                for acc in econ.active_acceptance_loops():
                    items.append(ContextItem(
                        "blocker",
                        f"acceptance_loop:{acc['contract_id']}:{acc['acceptance_idx']}",
                        f"AcceptanceLoop {acc['action']} contract={acc['contract_id']} check=#{acc['acceptance_idx']} "
                        f"streak={acc['streak']} scope={acc['scope']}",
                        True,
                    ))
                for skill in econ.list_skills(states=(SKILL_ACTIVE, SKILL_WEAKENED)):
                    items.append(ContextItem(
                        "micro_skill",
                        skill["skill_key"],
                        f"MicroSkill [{skill['authority_state']}] scope={skill['scope']}: "
                        f"use `{skill['canonical_command']}` instead of `{skill['failed_command']}`",
                        False,
                    ))
            except (OSError, ValueError):
                pass
        return items

    def build_context(
        self,
        session_id: str,
        *,
        budget_tokens: int = 1200,
        page: int = 0,
    ) -> dict[str, Any]:
        if budget_tokens < 32:
            raise WorkspaceError("context_budget_too_small:min=32")
        items = self._context_items(session_id)
        mandatory = [item for item in items if item.mandatory]
        optional = [item for item in items if not item.mandatory]
        sessions_path = self.state_dir / "sessions" / (hash_bytes(session_id.encode())+".json")
        sessions = _read_json(sessions_path, {"schema_version": SCHEMA_VERSION, "sessions": {}})
        session = sessions["sessions"].setdefault(session_id, {
            "project_id": self.project_id, "created_at": utc_now(), "deliveries": []
        })
        if session.get("project_id") != self.project_id:
            raise WorkspaceError("session_project_mismatch")
        previously_delivered = {
            content_id for delivery in session.get("deliveries", []) for content_id in delivery.get("content_ids", [])
        }
        ordered = mandatory + [item for item in optional if item.content_id not in previously_delivered]
        pages: list[list[ContextItem]] = []
        current: list[ContextItem] = []
        used = 0
        for item in ordered:
            size = item.estimated_tokens
            if current and used + size > budget_tokens:
                pages.append(current)
                current, used = [], 0
            current.append(item)
            used += size
            if used >= budget_tokens:
                pages.append(current)
                current, used = [], 0
        if current or not pages:
            pages.append(current)
        selected = pages[page] if page < len(pages) else []
        included_ids = [item.content_id for item in selected]
        omitted = [item.content_id for item in ordered if item.content_id not in included_ids]
        text = "\n\n".join(item.text for item in selected)
        delivery = {
            "delivery_id": f"CTX-{uuid.uuid4().hex[:12]}",
            "state_version": self._meta().get("state_version", 0),
            "page": page,
            "page_count": len(pages),
            "content_ids": included_ids,
            "estimated_tokens": sum(item.estimated_tokens for item in selected),
            "delivered_at": utc_now(),
        }
        session["deliveries"].append(delivery)
        _write_json(sessions_path, sessions)
        mandatory_omitted = [item.content_id for item in mandatory if item.content_id not in included_ids]
        return {
            "status": "PARTIAL_MANDATORY" if mandatory_omitted else "PASS",
            "project_id": self.project_id,
            "session_id": session_id,
            "state_version": delivery["state_version"],
            "page": page,
            "page_count": len(pages),
            "next_page": page + 1 if page + 1 < len(pages) else None,
            "estimated_tokens": delivery["estimated_tokens"],
            "content_ids": included_ids,
            "omitted_content_ids": omitted,
            "mandatory_omitted_content_ids": mandatory_omitted,
            "already_delivered_optional_ids": sorted(item.content_id for item in optional if item.content_id in previously_delivered),
            "text": text,
        }

    def _tx_folder(self, transaction_id: str) -> Path:
        return self.state_dir / "transactions" / _slug(transaction_id)

    def propose_changes(
        self,
        changes: Mapping[str, str | bytes | None],
        *,
        actor: str = "UNKNOWN",
        task_id: str | None = None,
        spec_id: str | None = None,
        requirement_ids: Sequence[str] = (),
        reason: str = "",
        authorized_scopes: Sequence[str] = (),
        dependencies: Sequence[str] = (),
    ) -> dict[str, Any]:
        if not changes:
            raise WorkspaceError("empty_proposal")
        transaction_id = f"TX-{uuid.uuid4().hex[:12]}"
        records: list[dict[str, Any]] = []
        normalized_scopes = [scope.strip("/\\") for scope in authorized_scopes]
        for path_value, content in sorted(changes.items()):
            target, rel = _safe_relative(self.root, path_value)
            if rel == "AI_STATE/workspace" or rel.startswith("AI_STATE/workspace/"):
                raise WorkspaceError(f"workspace_state_is_not_transaction_target:{rel}")
            if normalized_scopes and not any(
                rel == scope or rel.startswith(scope.rstrip("/") + "/") for scope in normalized_scopes
            ):
                raise WorkspaceError(f"target_outside_authorized_scopes:{rel}")
            before = _file_state(target)
            payload = None if content is None else (content.encode("utf-8") if isinstance(content, str) else bytes(content))
            records.append({
                "path": rel,
                "base_exists": before["exists"],
                "base_sha256": before["sha256"],
                "new_exists": payload is not None,
                "new_sha256": None if payload is None else hash_bytes(payload),
                "new_content_b64": None if payload is None else base64.b64encode(payload).decode("ascii"),
            })
        core = {
            "transaction_id": transaction_id,
            "project_id": self.project_id,
            "base_state_version": self._meta().get("state_version", 0),
            "changes": records,
            "dependencies": {rel:_file_state(path) for path,rel in (_safe_relative(self.root,x) for x in dependencies)},
        }
        proposal = {
            "schema_version": SCHEMA_VERSION,
            **core,
            "proposal_hash": hash_bytes(_json_bytes(core)),
            "status": "PROPOSED",
            "actor": actor or "UNKNOWN",
            "task_id": task_id,
            "spec_id": spec_id,
            "requirement_ids": list(requirement_ids),
            "reason": reason,
            "authorized_scopes": normalized_scopes,
            "proposed_at": utc_now(),
        }
        folder = self._tx_folder(transaction_id)
        folder.mkdir(parents=True, exist_ok=False)
        _write_json(folder / "proposal.json", proposal)
        self._bump()
        return {key: value for key, value in proposal.items() if key != "changes"} | {
            "changes": [{key: value for key, value in item.items() if key != "new_content_b64"} for item in records]
        }

    def _load_proposal(self, transaction_id: str) -> tuple[Path, dict[str, Any]]:
        folder = self._tx_folder(transaction_id)
        proposal = _read_json(folder / "proposal.json", None)
        if not proposal:
            raise WorkspaceError(f"unknown_transaction:{transaction_id}")
        return folder, proposal

    def _assert_base_current(self, proposal: Mapping[str, Any]) -> None:
        stale: list[dict[str, Any]] = []
        for rel, expected in proposal.get("dependencies", {}).items():
            path,_ = _safe_relative(self.root,rel)
            if _file_state(path)!=expected:
                raise StaleBaseError("dependency_changed_revalidate:"+rel)
        for item in proposal["changes"]:
            current = _file_state(self.root / item["path"])
            if current["exists"] != item["base_exists"] or current["sha256"] != item["base_sha256"]:
                stale.append({"path": item["path"], "expected": item["base_sha256"], "actual": current["sha256"]})
        if stale:
            raise StaleBaseError("stale_base:" + json.dumps(stale, ensure_ascii=False, sort_keys=True))

    def validate_transaction(
        self,
        transaction_id: str,
        *,
        checks: Sequence[Mapping[str, Any]] = (),
        validator: str = "UNKNOWN",
    ) -> dict[str, Any]:
        folder, proposal = self._load_proposal(transaction_id)
        if proposal["status"] not in {"PROPOSED", "VALIDATION_FAILED"}:
            raise WorkspaceError(f"transaction_not_proposed:{proposal['status']}")
        self._assert_base_current(proposal)
        failed = [dict(item) for item in checks if str(item.get("status", "PASS")).upper() != "PASS"]
        validation = {
            "transaction_id": transaction_id,
            "proposal_hash": proposal["proposal_hash"],
            "validator": validator or "UNKNOWN",
            "checks": [dict(item) for item in checks],
            "status": "FAIL" if failed else "PASS",
            "validated_at": utc_now(),
            "base_rechecked": True,
        }
        _write_json(folder / "validation.json", validation)
        proposal["status"] = "VALIDATION_FAILED" if failed else "VALIDATED"
        proposal["validated_at"] = validation["validated_at"]
        _write_json(folder / "proposal.json", proposal)
        self._bump()
        return validation

    def _prepare_journal(self, folder: Path, proposal: Mapping[str, Any]) -> dict[str, Any]:
        stage_root = folder / "staging"
        backup_root = folder / "backups"
        entries: list[dict[str, Any]] = []
        for index, item in enumerate(proposal["changes"], start=1):
            target = self.root / item["path"]
            stage = stage_root / f"{index:04d}.payload"
            backup = backup_root / f"{index:04d}.backup"
            if item["new_exists"]:
                payload = base64.b64decode(item["new_content_b64"])
                if hash_bytes(payload) != item["new_sha256"]:
                    raise WorkspaceError(f"proposal_payload_hash_mismatch:{item['path']}")
                _atomic_write(stage, payload)
            if item["base_exists"]:
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
            entries.append({
                "path": item["path"],
                "target": str(target),
                "stage": str(stage) if item["new_exists"] else None,
                "backup": str(backup) if item["base_exists"] else None,
                "base_sha256": item["base_sha256"],
                "new_sha256": item["new_sha256"],
                "new_exists": item["new_exists"],
                "applied": False,
            })
        journal = {
            "schema_version": SCHEMA_VERSION,
            "transaction_id": proposal["transaction_id"],
            "status": "PREPARED",
            "entries": entries,
            "prepared_at": utc_now(),
            "atomicity": "per-file atomic replace; multi-file recovery is journaled, not filesystem-wide atomic",
        }
        self._write_journal(folder / "journal.json", journal)
        return journal

    @staticmethod
    def _journal_digest(journal: Mapping[str, Any]) -> str:
        core = dict(journal)
        core.pop("journal_sha256", None)
        return hash_bytes(_json_bytes(core))

    def _write_journal(self, path: Path, journal: dict[str, Any]) -> None:
        journal["journal_sha256"] = self._journal_digest(journal)
        _write_json(path, journal)

    def _validate_journal(
        self,
        folder: Path,
        proposal: Mapping[str, Any],
        journal: Mapping[str, Any],
    ) -> None:
        required = {"schema_version", "transaction_id", "status", "entries", "prepared_at", "atomicity", "journal_sha256"}
        missing = sorted(required - set(journal))
        if missing:
            raise WorkspaceError("journal_incomplete:" + ",".join(missing))
        if journal.get("journal_sha256") != self._journal_digest(journal):
            raise WorkspaceError("journal_integrity_mismatch")
        if journal.get("transaction_id") != proposal.get("transaction_id"):
            raise WorkspaceError("journal_transaction_mismatch")
        if journal.get("status") not in {"PREPARED", "COMMITTING", "COMMITTED"}:
            raise WorkspaceError(f"journal_invalid_status:{journal.get('status')}")
        entries = journal.get("entries")
        if not isinstance(entries, list) or len(entries) != len(proposal.get("changes", [])):
            raise WorkspaceError("journal_entry_count_mismatch")
        folder_resolved = folder.resolve()
        for index, (entry, change) in enumerate(zip(entries, proposal["changes"]), start=1):
            if not isinstance(entry, dict):
                raise WorkspaceError(f"journal_entry_not_object:{index}")
            entry_required = {"path", "target", "stage", "backup", "base_sha256", "new_sha256", "new_exists", "applied"}
            absent = sorted(entry_required - set(entry))
            if absent:
                raise WorkspaceError(f"journal_entry_incomplete:{index}:" + ",".join(absent))
            target, safe_rel = _safe_relative(self.root, entry["path"])
            if safe_rel != change.get("path") or target != Path(entry["target"]).resolve():
                raise WorkspaceError(f"journal_target_mismatch:{entry['path']}")
            if entry.get("base_sha256") != change.get("base_sha256") or entry.get("new_sha256") != change.get("new_sha256"):
                raise WorkspaceError(f"journal_hash_contract_mismatch:{entry['path']}")
            for key in ("stage", "backup"):
                if entry.get(key):
                    try:
                        Path(entry[key]).resolve().relative_to(folder_resolved)
                    except ValueError as exc:
                        raise WorkspaceError(f"journal_{key}_outside_transaction:{entry['path']}") from exc
            if change.get("base_exists"):
                backup = Path(entry["backup"] or "")
                if not backup.is_file() or hash_file(backup) != change.get("base_sha256"):
                    raise WorkspaceError(f"journal_backup_invalid:{entry['path']}")
            if entry.get("new_exists") and not entry.get("applied"):
                stage = Path(entry["stage"] or "")
                if not stage.is_file() or hash_file(stage) != entry.get("new_sha256"):
                    raise WorkspaceError(f"journal_stage_invalid:{entry['path']}")
            if entry.get("applied"):
                current = _file_state(target)
                if current.get("exists") != bool(entry.get("new_exists")) or current.get("sha256") != entry.get("new_sha256"):
                    raise WorkspaceError(f"journal_applied_target_invalid:{entry['path']}")

    def _block_recovery(self, folder: Path, transaction_id: str, raw: bytes, reason: str) -> None:
        marker = {
            "status": "RECOVERY_BLOCKED",
            "transaction_id": transaction_id,
            "reason": reason,
            "journal_sha256": hash_bytes(raw),
            "journal_size": len(raw),
            "blocked_at": utc_now(),
            "forensic_note": "journal.json was preserved byte-for-byte; no project target was replayed",
        }
        _write_json(folder / "recovery-blocked.json", marker)

    def _apply_journal_entry(self, entry: dict[str, Any]) -> None:
        target = Path(entry["target"])
        if entry["new_exists"]:
            stage = Path(entry["stage"])
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage, target)
            if hash_file(target) != entry["new_sha256"]:
                raise WorkspaceError(f"post_commit_hash_mismatch:{entry['path']}")
        elif target.exists():
            target.unlink()
        entry["applied"] = True
        entry["applied_at"] = utc_now()

    def commit_transaction(self, transaction_id: str, *, simulate_crash_after: int | None = None) -> dict[str, Any]:
        with self._workspace_lock():
            folder, proposal = self._load_proposal(transaction_id)
            validation = _read_json(folder / "validation.json", None)
            if proposal["status"] != "VALIDATED" or not validation or validation.get("status") != "PASS":
                raise WorkspaceError(f"transaction_not_validated:{proposal['status']}")
            if validation.get("proposal_hash") != proposal.get("proposal_hash"):
                raise WorkspaceError("validation_proposal_hash_mismatch")
            try:
                self._assert_base_current(proposal)
            except StaleBaseError as exc:
                proposal["status"] = "CONFLICT_REFUSED"
                proposal["refusal_reason"] = str(exc)
                proposal["refused_at"] = utc_now()
                _write_json(folder / "proposal.json", proposal)
                raise
            journal = self._prepare_journal(folder, proposal)
            self._validate_journal(folder, proposal, journal)
            proposal["status"] = "COMMITTING"
            _write_json(folder / "proposal.json", proposal)
            journal["status"] = "COMMITTING"
            self._write_journal(folder / "journal.json", journal)
            for index, entry in enumerate(journal["entries"], start=1):
                self._apply_journal_entry(entry)
                self._write_journal(folder / "journal.json", journal)
                if simulate_crash_after is not None and index >= simulate_crash_after:
                    raise RuntimeError(f"simulated_crash_after:{index}")
            return self._finish_commit(folder, proposal, journal, recovered=False)

    def _finish_commit(
        self,
        folder: Path,
        proposal: dict[str, Any],
        journal: dict[str, Any],
        *,
        recovered: bool,
    ) -> dict[str, Any]:
        journal["status"] = "COMMITTED"
        journal["committed_at"] = utc_now()
        journal["recovered"] = recovered
        self._write_journal(folder / "journal.json", journal)
        proposal["status"] = "COMMITTED"
        proposal["committed_at"] = journal["committed_at"]
        proposal["recovered"] = recovered
        _write_json(folder / "proposal.json", proposal)
        for item in proposal["changes"]:
            event = {
                "change_id": f"CHG-{uuid.uuid4().hex[:12]}",
                "observed_at": utc_now(),
                "actor": proposal.get("actor", "UNKNOWN"),
                "reason": proposal.get("reason") or None,
                "task_id": proposal.get("task_id"),
                "spec_id": proposal.get("spec_id"),
                "requirement_ids": proposal.get("requirement_ids", []),
                "operation": "commit_delete" if not item["new_exists"] else ("commit_add" if not item["base_exists"] else "commit_modify"),
                "path": item["path"],
                "before_sha256": item["base_sha256"],
                "after_sha256": item["new_sha256"],
                "diff_ref": f"AI_STATE/workspace/transactions/{proposal['transaction_id']}/proposal.json",
                "verification": f"AI_STATE/workspace/transactions/{proposal['transaction_id']}/validation.json",
                "acceptance": None,
            }
            _append_jsonl(self.state_dir / "changes.jsonl", event)
        version = self._bump()
        self.render_changes()
        return {"status": "COMMITTED", "transaction_id": proposal["transaction_id"],
                "recovered": recovered, "state_version": version,
                "atomicity": journal["atomicity"]}

    def recover_transaction(self, transaction_id: str) -> dict[str, Any]:
        with self._workspace_lock():
            folder, proposal = self._load_proposal(transaction_id)
            journal_path = folder / "journal.json"
            if not journal_path.exists():
                raise WorkspaceError("transaction_has_no_recovery_journal")
            raw = journal_path.read_bytes()
            try:
                journal = json.loads(raw.decode("utf-8"))
                self._validate_journal(folder, proposal, journal)
            except (UnicodeDecodeError, json.JSONDecodeError, WorkspaceError, OSError, TypeError, ValueError) as exc:
                reason = f"{type(exc).__name__}:{exc}"
                self._block_recovery(folder, transaction_id, raw, reason)
                raise WorkspaceError("recovery_blocked_invalid_journal:" + reason) from exc
            if journal.get("status") == "COMMITTED":
                return {"status": "COMMITTED", "transaction_id": transaction_id, "recovered": False}
            if proposal.get("status") != "COMMITTING":
                raise WorkspaceError(f"transaction_not_recoverable:{proposal.get('status')}")
            for entry in journal["entries"]:
                target = Path(entry["target"])
                if entry["applied"]:
                    current = _file_state(target)
                    if current["exists"] != bool(entry["new_exists"]) or current["sha256"] != entry["new_sha256"]:
                        raise WorkspaceError(f"recovery_target_diverged:{entry['path']}")
                    continue
                current = _file_state(target)
                expected_exists = entry["base_sha256"] is not None
                if current["sha256"] != entry["base_sha256"] or current["exists"] != expected_exists:
                    raise WorkspaceError(f"recovery_unapplied_target_diverged:{entry['path']}")
                self._apply_journal_entry(entry)
                self._write_journal(journal_path, journal)
            return self._finish_commit(folder, proposal, journal, recovered=True)


def reference_token_count(text: str) -> int:
    """Deterministic public benchmark tokenizer; not a model billing tokenizer."""
    return len(re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE))


def benchmark_repeated_context(
    workspace: ProjectWorkspace,
    tasks: Sequence[str],
    *,
    budget_tokens: int = 1200,
) -> dict[str, Any]:
    source_documents = []
    for path in (workspace.root / "README.md", workspace.root / "START_HERE.md",
                 workspace.root / "NEXT.md", workspace.root / "FEATURE_STATUS.md",
                 workspace.root / "CHANGES.md", workspace.root / "SKILL_CATALOG.md"):
        if path.exists():
            source_documents.append(path.read_text(encoding="utf-8", errors="replace"))
    baseline_text = "\n\n".join(source_documents)
    runs: list[dict[str, Any]] = []
    for index, task in enumerate(tasks, start=1):
        packet = workspace.build_context(f"benchmark-{index}", budget_tokens=budget_tokens)
        baseline_tokens = reference_token_count(task + "\n" + baseline_text)
        resume_tokens = reference_token_count(task + "\n" + packet["text"])
        saving = 0.0 if not baseline_tokens else (baseline_tokens - resume_tokens) / baseline_tokens * 100.0
        runs.append({"task": task, "baseline_tokens": baseline_tokens, "resume_tokens": resume_tokens,
                     "saving_percent": round(saving, 2), "correctness_guard": packet["status"] == "PASS",
                     "mandatory_omitted": packet["mandatory_omitted_content_ids"]})
    average = sum(item["saving_percent"] for item in runs) / len(runs) if runs else 0.0
    return {
        "status": "PASS" if runs and all(item["correctness_guard"] for item in runs) else "INCOMPLETE",
        "method": "repeated-task context-size comparison using laca.reference_token_count",
        "tokenizer_boundary": "deterministic reference tokenizer; not an OpenAI/model billing tokenizer",
        "target_percent": 35.0,
        "measured_average_saving_percent": round(average, 2),
        "target_met": average >= 35.0,
        "runs": runs,
    }
