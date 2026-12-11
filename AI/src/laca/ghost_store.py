"""Exact, cold-addressable context records for LACA.

Ghost records preserve a historical text payload and its provenance. A record
is reference material, never canonical authority or an automatic project edit.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from .knowledge_state import KnowledgeState


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _metadata_digest(record: dict[str, Any]) -> str:
    payload = {key: value for key, value in record.items() if key != "metadata_sha256"}
    return _digest(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


class GhostStore:
    def __init__(self, root: str | Path, state_dir: str | Path | None = None):
        self.root = Path(root).resolve()
        self.state_dir = Path(state_dir).resolve() if state_dir else self.root / "AI_STATE" / "ghost"
        self.records_dir = self.state_dir / "records"
        self.blobs_dir = self.state_dir / "blobs"

    def _record_path(self, ghost_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", ghost_id):
            raise ValueError("ghost id must contain only letters, digits, dot, underscore, or hyphen")
        return self.records_dir / f"{ghost_id}.json"

    def put(self, ghost_id: str, source_path: str, record_type: str = "context",
            provenance: str = "local-project-file") -> dict[str, Any]:
        source = (self.root / source_path).resolve()
        if self.root not in source.parents or not source.is_file():
            raise ValueError("Ghost source must be an existing file inside the project root")
        data = source.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("This Ghost adapter currently accepts UTF-8 text records only") from exc
        rel_path = source.relative_to(self.root).as_posix()
        payload_hash = _digest(data)
        existing_path = self._record_path(ghost_id)
        if existing_path.exists():
            existing = json.loads(existing_path.read_text(encoding="utf-8"))
            if existing.get("content_sha256") != payload_hash:
                raise ValueError("Ghost IDs are immutable; use a new ID for changed content")
            return {"status": "PASS", "ghost_id": ghost_id, "already_stored": True,
                    "fidelity_class": existing["fidelity_class"], "content_sha256": payload_hash}
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        blob = self.blobs_dir / f"{payload_hash}.utf8"
        if not blob.exists():
            blob.write_bytes(data)
        latest = KnowledgeState(self.root).latest()
        checkpoint_entry = latest.get("files", {}).get(rel_path) if latest else None
        record = {
            "schema_version": 1,
            "ghost_id": ghost_id,
            "record_type": record_type,
            "anchor_id": "file:" + hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:20],
            "source_path": rel_path,
            "source_sha256": payload_hash,
            "content_sha256": payload_hash,
            "source_checkpoint_generation": latest.get("generation") if latest else None,
            "checkpoint_freshness_at_capture": (
                "CURRENT" if checkpoint_entry and checkpoint_entry["sha256"] == payload_hash
                else "UNTRACKED" if not checkpoint_entry else "STALE_AT_CAPTURE"
            ),
            "provenance": provenance,
            "fidelity_class": "EXACT",
            "approximation": None,
            "status": "COLD",
            "authority": "REFERENCE_ONLY",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        record["metadata_sha256"] = _metadata_digest(record)
        self.records_dir.mkdir(parents=True, exist_ok=True)
        temp = existing_path.with_name(existing_path.name + ".tmp")
        temp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(existing_path)
        return {"status": "PASS", "ghost_id": ghost_id, "already_stored": False,
                "fidelity_class": "EXACT", "content_sha256": payload_hash,
                "checkpoint_freshness_at_capture": record["checkpoint_freshness_at_capture"]}

    def _load(self, ghost_id: str) -> tuple[dict[str, Any] | None, bytes | None]:
        path = self._record_path(ghost_id)
        if not path.exists():
            return None, None
        record = json.loads(path.read_text(encoding="utf-8"))
        blob = self.blobs_dir / f"{record['content_sha256']}.utf8"
        if not blob.is_file():
            return record, None
        data = blob.read_bytes()
        if _digest(data) != record["content_sha256"]:
            return record, None
        return record, data

    def wake(self, ghost_id: str, max_bytes: int = 65536, offset: int = 0) -> dict[str, Any]:
        if max_bytes < 1 or max_bytes > 10_485_760:
            raise ValueError("max_bytes must be between 1 and 10485760")
        if offset < 0:
            raise ValueError("offset must be non-negative")
        record, data = self._load(ghost_id)
        if record is None:
            return {"status": "NOT_FOUND", "ghost_id": ghost_id}
        if data is None:
            return {"status": "INTEGRITY_ERROR", "ghost_id": ghost_id, "fidelity_class": record["fidelity_class"]}
        source = self.root / record["source_path"]
        freshness = "MISSING"
        if source.is_file():
            freshness = "CURRENT" if _digest(source.read_bytes()) == record["source_sha256"] else "STALE"
        start = min(offset, len(data))
        while start < len(data) and (data[start] & 0xC0) == 0x80:
            start += 1
        end = min(len(data), start + max_bytes)
        while end > start and end < len(data) and (data[end] & 0xC0) == 0x80:
            end -= 1
        complete = start == 0 and end == len(data)
        integrity = "PASS" if record.get("metadata_sha256") == _metadata_digest(record) else (
            "LEGACY_UNCHECKED" if "metadata_sha256" not in record else "FAILED")
        if integrity == "FAILED":
            return {"status": "INTEGRITY_ERROR", "ghost_id": ghost_id, "reason": "metadata_hash_mismatch"}
        return {"status": "PASS" if complete else "PARTIAL", "ghost_id": ghost_id, "record_type": record["record_type"],
                "anchor_id": record["anchor_id"], "fidelity_class": "EXACT",
                "freshness": freshness, "authority": "REFERENCE_ONLY",
                "provenance": record["provenance"], "content_sha256": record["content_sha256"],
                "metadata_integrity": integrity, "offset": start, "next_offset": end,
                "total_bytes": len(data), "complete": complete, "text": data[start:end].decode("utf-8")}

    def verify(self, ghost_id: str) -> dict[str, Any]:
        record, data = self._load(ghost_id)
        if record is None:
            return {"status": "NOT_FOUND", "ghost_id": ghost_id}
        metadata_ok = record.get("metadata_sha256") == _metadata_digest(record)
        legacy = "metadata_sha256" not in record
        return {"status": "PASS" if data is not None and (metadata_ok or legacy) else "INTEGRITY_ERROR",
                "ghost_id": ghost_id, "fidelity_class": record["fidelity_class"],
                "content_sha256": record["content_sha256"],
                "metadata_integrity": "PASS" if metadata_ok else ("LEGACY_UNCHECKED" if legacy else "FAILED")}

    def list_records(self) -> dict[str, Any]:
        items=[]
        if self.records_dir.exists():
            for path in sorted(self.records_dir.glob("*.json")):
                record=json.loads(path.read_text(encoding="utf-8"))
                record.pop("text", None)
                items.append(record)
        return {"status": "PASS", "ghost_count": len(items), "records": items}
