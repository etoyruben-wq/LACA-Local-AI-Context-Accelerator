"""Zero-dependency, zero-float, zero-slash-literal chat-mode patch applier for LACA SSD contracts."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.joinpath("AI", "src")))

from laca.ssd import (  # noqa: E402
    SSDAgentError,
    _path_matches_prefixes,
    _validate_agent_lease_and_contract,
    agent_read_context,
    agent_signal_done,
)

SEP = chr(47)
DEV_NULL = SEP + "dev" + SEP + "null"
PREFIX_A = "a" + SEP
PREFIX_B = "b" + SEP

FENCE_BEFORE_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*(?=<<<LACA_PATCH_BEGIN)")
FENCE_AFTER_RE = re.compile(r"(?<=<<<LACA_PATCH_END>>>)\s*```")
MARKER_OPEN_ANY_RE = re.compile(r"<<<LACA_PATCH_BEGIN([^>]*)>>>")
MARKER_CONTRACT_RE = re.compile(r"^\s+contract\s*=\s*([A-Za-z0-9._:-]+)\s*$")
MARKER_END_RE = re.compile(r"<<<LACA_PATCH_END>>>")
NOTES_BEGIN_RE = re.compile(r"<<<LACA_NOTES_BEGIN>>>")
NOTES_END_RE = re.compile(r"<<<LACA_NOTES_END>>>")
HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


def _strip_md_fences(text: str) -> str:
    cleaned = text.replace("\r\n", "\n")
    cleaned = FENCE_BEFORE_RE.sub("", cleaned)
    cleaned = FENCE_AFTER_RE.sub("", cleaned)
    return cleaned


def _normalize_diff_paths(diff_block: str) -> str:
    out: list[str] = []
    for line in diff_block.split("\n"):
        if line.startswith("--- ") or line.startswith("+++ "):
            line = line.replace("\\", SEP)
        out.append(line)
    return "\n".join(out)


def parse_chat_patch_blocks(raw_text: str) -> tuple[str, str, str]:
    """Extract (contract_id, normalized_diff_block, notes) or raise PATCH_PARSE_ERROR (exit 2)."""
    text = _strip_md_fences(raw_text)
    m_open = MARKER_OPEN_ANY_RE.search(text)
    if not m_open:
        raise SSDAgentError(
            "PATCH_PARSE_ERROR",
            "no <<<LACA_PATCH_BEGIN contract=...>>> found after fence-stripping",
            must_acknowledge=False,
            exit_code=2,
        )
    attr_part = m_open.group(1)
    m_cid = MARKER_CONTRACT_RE.match(attr_part)
    if not m_cid:
        raise SSDAgentError(
            "PATCH_PARSE_ERROR",
            f"malformed contract attribute in opening marker: {m_open.group(0)!r}",
            must_acknowledge=False,
            exit_code=2,
        )
    contract_id = m_cid.group(1).strip()
    m_end = MARKER_END_RE.search(text, m_open.end())
    if not m_end:
        raise SSDAgentError(
            "PATCH_PARSE_ERROR",
            "opening marker without matching <<<LACA_PATCH_END>>>",
            must_acknowledge=False,
            exit_code=2,
        )
    diff_raw = text[m_open.end():m_end.start()].strip("\n")
    if not diff_raw.strip():
        raise SSDAgentError(
            "PATCH_PARSE_ERROR",
            "empty diff block inside LACA_PATCH markers",
            must_acknowledge=False,
            exit_code=2,
        )
    diff_block = _normalize_diff_paths(diff_raw)

    notes = ""
    nb = NOTES_BEGIN_RE.search(text, m_end.end())
    if nb:
        ne = NOTES_END_RE.search(text, nb.end())
        if not ne:
            raise SSDAgentError(
                "PATCH_PARSE_ERROR",
                "opening <<<LACA_NOTES_BEGIN>>> without <<<LACA_NOTES_END>>>",
                must_acknowledge=False,
                exit_code=2,
            )
        notes = text[nb.end():ne.start()].strip()
    return contract_id, diff_block, notes


def _clean_diff_path(raw_path: str, contract_id: str) -> str:
    path = raw_path.strip().split("\t", 1)[0].strip()
    if path == DEV_NULL:
        return ""
    path = path.replace("\\", SEP)
    for prefix in (PREFIX_A, PREFIX_B):
        if path.startswith(prefix):
            path = path[len(prefix):]
            break
    path = path.lstrip(SEP)
    stage_prefix = f"staging{SEP}contract-{contract_id}{SEP}"
    if path.startswith(stage_prefix):
        path = path[len(stage_prefix):]
    parts = [p for p in path.split(SEP) if p]
    if not parts or any(p in {".", ".."} for p in parts):
        raise SSDAgentError("PATCH_PARSE_ERROR", f"invalid patch target path: {raw_path!r}", exit_code=2)
    return SEP.join(parts)


def _apply_hunks_to_lines(original_lines: list[str], hunk_lines: list[str], rel_path: str) -> list[str]:
    if not any(HUNK_HEADER_RE.match(ln) for ln in hunk_lines):
        raise SSDAgentError("PATCH_PARSE_ERROR", f"missing @@ hunk header in diff for {rel_path}", exit_code=2)
    result: list[str] = []
    orig_idx = 0
    idx = 0
    total = len(hunk_lines)
    while idx < total:
        line = hunk_lines[idx]
        m = HUNK_HEADER_RE.match(line)
        if not m:
            idx += 1
            continue
        old_start = int(m.group(1))
        target_orig_idx = max(0, old_start - 1)
        if target_orig_idx < orig_idx or target_orig_idx > len(original_lines):
            raise SSDAgentError("STAGING_MISMATCH", f"hunk line offset out of bounds in {rel_path}: {line}", exit_code=13)
        result.extend(original_lines[orig_idx:target_orig_idx])
        orig_idx = target_orig_idx
        idx += 1
        while idx < total and not HUNK_HEADER_RE.match(hunk_lines[idx]):
            hline = hunk_lines[idx]
            if hline.startswith("\\ No newline"):
                idx += 1
                continue
            if hline.startswith(" "):
                expected = hline[1:]
                if orig_idx >= len(original_lines) or original_lines[orig_idx] != expected:
                    raise SSDAgentError("STAGING_MISMATCH", f"context mismatch in {rel_path} at line {orig_idx + 1}", exit_code=13)
                result.append(expected)
                orig_idx += 1
            elif hline.startswith("-"):
                expected = hline[1:]
                if orig_idx >= len(original_lines) or original_lines[orig_idx] != expected:
                    raise SSDAgentError("STAGING_MISMATCH", f"delete-line mismatch in {rel_path} at line {orig_idx + 1}", exit_code=13)
                orig_idx += 1
            elif hline.startswith("+"):
                result.append(hline[1:])
            elif hline == "":
                pass
            else:
                raise SSDAgentError("PATCH_PARSE_ERROR", f"malformed unified diff line in {rel_path}: {hline!r}", exit_code=2)
            idx += 1
    result.extend(original_lines[orig_idx:])
    return result


def apply_chat_response(
    project_root: str | Path,
    response_text: str,
    *,
    agent_id: str = "chat-agent",
    lease_token: str = "",
    signal_done: bool = False,
) -> dict[str, Any]:
    # 1. Parse markers & validate syntax FIRST so malformed markers return PATCH_PARSE_ERROR (exit 2)
    patch_cid, patch_body, notes = parse_chat_patch_blocks(response_text)

    # 2. Validate fresh context_state.json (P0-1 STALE_CONTEXT guard)
    root_path = Path(project_root).resolve()
    if lease_token:
        _, active, stage_dir, _ = _validate_agent_lease_and_contract(
            root_path, patch_cid, lease_token, mode="apply_patch"
        )
    else:
        ctx = agent_read_context(root_path, check_freshness=True)
        loop = ctx.get("loop_guard") or {}
        if loop.get("state") == "HALT":
            raise SSDAgentError("LOOP_GUARD_HALT", str(loop.get("reason") or "Loop Guard HALT"), must_acknowledge=True, exit_code=13)
        active = ctx.get("active_contract")
        if not isinstance(active, dict):
            raise SSDAgentError("CONTRACT_NOT_FOUND", "no active_contract in context_state.json", must_acknowledge=True, exit_code=13)
        if patch_cid != active.get("id"):
            raise SSDAgentError(
                "CONTRACT_NOT_FOUND",
                f"patch contract={patch_cid!r} does not match active_contract={active.get('id')!r}",
                must_acknowledge=True,
                exit_code=13,
            )
        stage_rel = str(active["staging_path"])
        stage_dir = root_path.joinpath(*stage_rel.split(SEP)).resolve()
        if root_path not in stage_dir.parents or not stage_dir.is_dir():
            raise SSDAgentError("STAGING_MISMATCH", f"staging directory missing: {stage_rel}", exit_code=13)

    scope_in = active.get("scope_in") or []
    scope_out = active.get("scope_out") or []

    raw_lines = patch_body.splitlines()
    file_patches: list[tuple[str, list[str]]] = []
    cur_target = ""
    cur_hunks: list[str] = []

    i = 0
    while i < len(raw_lines):
        ln = raw_lines[i]
        if ln.startswith("--- ") and i + 1 < len(raw_lines) and raw_lines[i + 1].startswith("+++ "):
            if cur_target:
                file_patches.append((cur_target, cur_hunks))
            old_p = _clean_diff_path(ln[4:], patch_cid)
            new_p = _clean_diff_path(raw_lines[i + 1][4:], patch_cid)
            cur_target = new_p or old_p
            cur_hunks = []
            i += 2
            continue
        if cur_target:
            cur_hunks.append(ln)
        i += 1
    if cur_target:
        file_patches.append((cur_target, cur_hunks))

    if not file_patches:
        raise SSDAgentError("PATCH_PARSE_ERROR", "no unified diff file headers (--- and +++) found in patch block", exit_code=2)

    applied_files: list[str] = []
    for rel_path, hunks in file_patches:
        if _path_matches_prefixes(rel_path, scope_out):
            raise SSDAgentError("SCOPE_OUT_VIOLATION", f"patch attempted to modify forbidden scope_out: {rel_path}", must_acknowledge=True, exit_code=13)
        if not _path_matches_prefixes(rel_path, scope_in):
            raise SSDAgentError("STAGING_MISMATCH", f"patch target outside scope_in: {rel_path}", exit_code=13)
        target_file = stage_dir.joinpath(*rel_path.split(SEP)).resolve()
        if stage_dir not in target_file.parents:
            raise SSDAgentError("STAGING_MISMATCH", f"patch path escapes staging: {rel_path}", exit_code=13)
        orig_lines = target_file.read_text(encoding="utf-8").splitlines() if target_file.is_file() else []
        updated_lines = _apply_hunks_to_lines(orig_lines, hunks, rel_path)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_f = target_file.with_name(f".{target_file.name}.patch.tmp")
        with open(tmp_f, "wb") as bf:
            bf.write(("\n".join(updated_lines) + "\n").encode("utf-8"))
        os.replace(tmp_f, target_file)
        applied_files.append(rel_path)

    if notes and not signal_done:
        log_file = stage_dir.joinpath("agent_reasoning.log")
        with log_file.open("a", encoding="utf-8", newline="\n") as lf:
            lf.write(f"[chat-patch] agent={agent_id}: {notes}\n")

    done_result = None
    if signal_done:
        if not lease_token:
            raise SSDAgentError("INVALID_LEASE_TOKEN", "--lease-token is required when --signal-done is set", exit_code=13)
        done_result = agent_signal_done(
            root_path,
            patch_cid,
            lease_token=lease_token,
            agent_id=agent_id,
            notes=notes,
        )

    return {
        "ok": True,
        "status": "PASS",
        "contract_id": patch_cid,
        "applied_files": applied_files,
        "notes_recorded": bool(notes),
        "signal_done": done_result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply structured chat-agent patch into SSD staging")
    parser.add_argument("patch_file", help="Path to text file containing LACA_PATCH_BEGIN response (or - for stdin)")
    parser.add_argument("--root", default=".", help="Project root")
    parser.add_argument("--agent-id", default="chat-agent", help="Agent session identifier")
    parser.add_argument("--lease-token", default="", help="Contract lease token (required with --signal-done)")
    parser.add_argument("--signal-done", action="store_true", help="Also write and verify DONE.json after applying patch")
    args = parser.parse_args(argv)

    try:
        raw_text = sys.stdin.read() if args.patch_file == "-" else Path(args.patch_file).read_text(encoding="utf-8")
        report = apply_chat_response(
            args.root,
            raw_text,
            agent_id=args.agent_id,
            lease_token=args.lease_token,
            signal_done=args.signal_done,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except SSDAgentError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2), file=sys.stderr)
        return int(exc.exit_code)
    except OSError as exc:
        print(json.dumps({"ok": False, "error_code": "IO_ERROR", "message": str(exc), "must_acknowledge": False}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
