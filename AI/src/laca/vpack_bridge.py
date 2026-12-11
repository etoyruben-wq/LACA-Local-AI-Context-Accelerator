"""Read-only V-PACK-shaped projection from LACA project state.

This adapter does not encode a V-PACK runtime format. It exposes typed state,
base references, deltas, dependencies, provenance, and Ghost handles for review.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .ghost_store import GhostStore
from .knowledge_state import KnowledgeState
from .scar_store import ScarStore


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_vpack_projection(root: str | Path, state_dir: str | Path | None = None) -> dict[str, Any]:
    state = KnowledgeState(root, state_dir)
    checkpoint = state.latest()
    if checkpoint is None:
        raise ValueError("No knowledge checkpoint exists; run laca state checkpoint first")
    delta = state.delta()
    objects = []
    for path, item in sorted(checkpoint["files"].items()):
        objects.append({
            "object_id": item["anchor"],
            "object_type": "project_file",
            "state_id": item["sha256"],
            "version": checkpoint["generation"],
            "state": {"path": path, "size_bytes": item["size"], "sha256": item["sha256"]},
            "relations": {"status": "NOT_ANALYZED", "items": []},
            "dependencies": {"status": "NOT_ANALYZED", "items": []},
            "provenance": {"source": "local_project_file", "path": path, "sha256": item["sha256"]},
            "authority": "observed_file_state",
            "uncertainty": None,
        })
    events = [{
        "event_id": _canonical_hash(change),
        "event_type": f"FILE_{change['kind'].upper()}",
        "object_id": change["anchor"],
        "path": change["path"],
        "base_generation": checkpoint["generation"],
        "before_state_id": change["before"],
        "after_state_id": change["after"],
        "provenance": {"source": "local_delta_scan"},
    } for change in delta["changes"]]
    state_root = state.state_dir.parent
    environment_profile = None
    profile_path = state_root / "environment" / "latest.json"
    if profile_path.is_file():
        try:
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            environment_profile = {
                "profile_id": profile.get("environment_id"),
                "host": profile.get("host", {}),
                "tools": profile.get("tools", {}),
                "project_constraints": profile.get("project_constraints", {}),
                "provenance": "observed_host_and_declared_project_metadata",
                "authority": "environment_observation",
            }
        except (OSError, ValueError, TypeError):
            environment_profile = {"status": "UNREADABLE", "authority": "none"}
    action_path = state_root / "environment" / "tool_actions.jsonl"
    if action_path.is_file():
        try:
            for raw in action_path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]:
                try:
                    action = json.loads(raw)
                except ValueError:
                    continue
                events.append({
                    "event_id": action.get("action_id"), "event_type": "TOOL_ACTION",
                    "tool": action.get("tool"), "language": action.get("language"),
                    "environment_id": action.get("environment_id"),
                    "inputs": action.get("inputs", []), "outputs_before": action.get("outputs_before", []),
                    "outputs_after": action.get("outputs_after", []),
                    "exit_code": action.get("exit_code"), "timestamp": action.get("timestamp"),
                    "provenance": {"source": "explicit_laca_env_run", "attribution": action.get("attribution")},
                })
        except OSError:
            pass
    scar_path = state_root / "scars.sqlite"
    scar_records: list[dict[str, Any]] = []
    scar_audit: dict[str, Any] = {"status": "NO_LEDGER", "immutability": "NOT_APPLICABLE"}
    if scar_path.is_file():
        try:
            scars = ScarStore(scar_path)
            scar_audit = scars.verify()
            scar_records = scars.list_scars(include_deprecated=True, limit=1000)["scars"]
        except (OSError, ValueError):
            scar_audit = {"status": "UNREADABLE", "immutability": "UNKNOWN"}
    economizer_state = None
    econ_path = state_root.joinpath("economizer.sqlite")
    if econ_path.is_file():
        try:
            from .economizer import TokenEconomizer
            econ_summary = TokenEconomizer(state.root, econ_path).status()
            economizer_state = {
                "arithmetic_policy": econ_summary["arithmetic_policy"],
                "judge_model_used": econ_summary["judge_model_used"],
                "micro_skill_counts": econ_summary["micro_skill_counts"],
                "active_micro_skills": econ_summary["active_micro_skills"],
                "loop_alerts": econ_summary["loop_alerts"],
                "acceptance_loop_alerts": econ_summary["acceptance_loop_alerts"],
                "tool_mask": econ_summary["tool_mask"],
                "authority": "deterministic_execution_observation_not_canonical_spec",
            }
        except (OSError, ValueError):
            economizer_state = {"status": "UNREADABLE", "authority": "none"}
    contract_state = None
    coord_db = state_root.joinpath("coordination.sqlite")
    if coord_db.is_file():
        try:
            from .ssd import SSDController
            ssd_summary = SSDController(state.root).status()
            if ssd_summary["contract_count"] > 0 or ssd_summary["admin_audit_events"] > 0:
                contract_state = {
                    "contract_count": ssd_summary["contract_count"],
                    "counts_by_state": ssd_summary["counts_by_state"],
                    "revert_count": ssd_summary["revert_count"],
                    "admin_audit_events": ssd_summary["admin_audit_events"],
                    "contracts": ssd_summary["contracts"],
                    "authority": "verified_ssd_execution_contracts",
                }
        except (OSError, ValueError):
            contract_state = {"status": "UNREADABLE", "authority": "none"}
    ghost_records = GhostStore(state.root, state.state_dir.parent / "ghost").list_records()["records"]
    world_base = {
        "world_id": state.project_id,
        "checkpoint_id": f"{state.project_id}@{checkpoint['generation']}",
        "generation": checkpoint["generation"],
        "created_at": checkpoint["created_at"],
        "state_hash": _canonical_hash(checkpoint["files"]),
        "object_count": len(objects),
    }
    projection = {
        "format": "LACA_VPACK_BRIDGE_PROJECTION",
        "schema_version": "1",
        "integration_status": "PROJECTION_ONLY",
        "runtime_encoding": "NOT_IMPLEMENTED",
        "canonical_commit": False,
        "WORLD": {"world_id": state.project_id, "root_name": state.root.name,
                  "object_ids": [item["object_id"] for item in objects]},
        "WORLD_BASE": world_base,
        "OBJECT": objects,
        "EVENT": events,
        "GHOST_HANDLE": [{
            "ghost_id": item["ghost_id"],
            "anchor_id": item["anchor_id"],
            "source_path": item["source_path"],
            "state_id": item["content_sha256"],
            "fidelity_class": item["fidelity_class"],
            "authority": item["authority"],
            "provenance": item["provenance"],
            "status": item["status"],
        } for item in ghost_records],
        "ENVIRONMENT_PROFILE": environment_profile,
        "ECONOMIZER_STATE": economizer_state,
        "CONTRACT_STATE": contract_state,
        "SCAR_HANDLE": [{
            "scar_id": item["scar_id"], "title": item["title"], "scopes": item["scopes"],
            "severity": item["severity"], "status": item["status"], "error": item["error"],
            "correction": item["correction"], "evidence": item["evidence"],
            "authority": "negative_experience_warning_not_canonical_decision",
        } for item in scar_records],
        "WORM_AUDIT": scar_audit,
        "RESTORE_POLICY": {
            "activate_on_export": False,
            "exact_ghost_only": True,
            "approximate_ghost": "not_implemented",
            "unverified_state_is_authoritative": False,
        },
        "INTEGRITY": {"algorithm": "SHA-256", "projection_hash": None},
    }
    projection["INTEGRITY"]["projection_hash"] = _canonical_hash(projection)
    return projection
