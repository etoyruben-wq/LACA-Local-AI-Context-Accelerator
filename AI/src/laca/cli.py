from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

VERSION = "1.0.0.dev10"
from .knowledge_state import KnowledgeState
from .coordination import CoordinationStore
from .ghost_store import GhostStore
from .vpack_bridge import build_vpack_projection
from .environment import EnvironmentProfiler
from .scar_store import ScarStore
from .economizer import TokenEconomizer, TOOL_CATEGORIES, PROFILE_ALLOWED_CATEGORIES, VALID_SKILL_STATES
from .ssd import (
    SSDAgentError,
    SSDController,
    agent_abort_contract,
    agent_read_context,
    agent_signal_done,
    agent_start_contract,
    parse_contract_text,
    require_admin_token,
    validate_contract,
)
from .workspace_cli import add_workspace_parsers

DEFAULT_EXCLUDE_DIRS = {
    ".git", ".hg", ".svn", ".idea", ".vscode", ".cache", ".pytest_cache",
    "node_modules", "bower_components", "dist", "build", "target", "out",
    "__pycache__", ".mypy_cache", ".ruff_cache", ".venv", "venv", "env",
    "coverage", ".next", ".nuxt", ".turbo", ".parcel-cache", "AI", "AI_OUT", "AI_STATE",
}

DEFAULT_EXCLUDE_PATTERNS = [
    "*.pyc", "*.pyo", "*.pyd", "*.so", "*.dll", "*.exe", "*.obj", "*.o",
    "*.a", "*.lib", "*.dylib", "*.class", "*.jar", "*.war", "*.ear",
    "*.zip", "*.tar", "*.gz", "*.7z", "*.rar", "*.iso", "*.img", "*.bin",
    "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.mp4", "*.mov", "*.avi",
    "*.mp3", "*.wav", "*.flac", "*.pdf", "*.sqlite", "*.db", "*.lock",
]

# LACA must never rank itself as the host project. These folders are tool/state/output
# layers and are excluded from project scans and project maps by default.
LACA_TOOL_DIRS = {"ai", "ai_out", "ai_state", "laca_out"}

TEXT_EXTENSIONS = {
    ".txt", ".md", ".mdx", ".rst", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".css", ".scss", ".html",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".hh", ".cs", ".java", ".go", ".rs", ".rb", ".php",
    ".sh", ".bat", ".ps1", ".sql", ".xml", ".csv", ".tsv", ".dockerfile", ".gitignore",
}

DOMAIN_KEYWORDS: dict[str, dict[str, float]] = {
    "source": {"src": 1.2, "code": 1.0, "function": 0.7, "class": 0.8, "def": 0.7, "import": 0.5, "module": 0.9},
    "tests": {"test": 2.0, "pytest": 1.7, "unittest": 1.5, "assert": 1.2, "coverage": 0.8},
    "docs": {"readme": 2.0, "docs": 1.5, "guide": 1.3, "quickstart": 1.4, "manual": 1.2, "usage": 1.1, "instruction": 1.2},
    "config": {"config": 1.4, "pyproject": 2.0, "package": 1.2, "workflow": 1.1, "settings": 1.0, "manifest": 1.0},
    "report": {"report": 1.8, "status": 1.5, "validation": 1.7, "result": 1.4, "summary": 1.2, "log": 1.0},
    "agent": {"agent": 1.7, "cursor": 1.2, "codex": 1.2, "continue": 1.1, "claude": 1.1, "ollama": 1.1, "prompt": 1.2, "antigravity": 1.2},
}

STATUS_KEYWORDS: dict[str, dict[str, float]] = {
    "pass": {"pass": 2.0, "passed": 1.8, "success": 1.4, "ok": 0.8, "complete": 1.0, "done": 0.9},
    "fail": {"fail": 2.0, "failed": 1.8, "error": 1.4, "exception": 1.3, "broken": 1.5},
    "blocked": {"blocked": 2.0, "blocker": 1.8, "todo": 1.0, "missing": 1.0, "not_100": 1.3, "pending": 0.8},
    "draft": {"draft": 1.4, "wip": 1.2, "prototype": 1.0, "experimental": 1.0},
}

TYPE_WEIGHTS = {
    ".md": 0.95, ".mdx": 0.95, ".rst": 0.9,
    ".py": 1.0, ".js": 0.95, ".ts": 0.95, ".tsx": 0.95, ".jsx": 0.95,
    ".json": 0.8, ".yaml": 0.8, ".yml": 0.8, ".toml": 0.85,
    ".bat": 0.75, ".ps1": 0.75, ".sh": 0.75,
}

# Unicode-aware tokenizer: keeps Ukrainian/Cyrillic identifiers and mixed Latin/Cyrillic file names.
# This is intentionally simple and dependency-free for public/local use.
TOKEN_RE = re.compile(r"[\w]+(?:[.+#-][\w]+)*", re.UNICODE)

@dataclass
class FileNode:
    id: str
    path: str
    rel_path: str
    ext: str
    size: int
    mtime: float
    sha256: str
    is_text: bool
    domain: str
    status: str
    x: float
    z: float
    y: float
    score: float
    reason: list[str] = field(default_factory=list)
    sample_chars: int = 0
    first_seen_ts: float = 0.0
    first_seen_iso: str = ""
    last_seen_ts: float = 0.0
    last_seen_iso: str = ""
    last_modified_ts: float = 0.0
    last_modified_iso: str = ""
    last_scanned_ts: float = 0.0
    last_scanned_iso: str = ""
    changed_in_run: bool = True
    map_generation: int = 1
    last_status: str = "new"


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_patterns(value: str | None) -> list[str]:
    if not value:
        return []
    return [p.strip() for p in value.split(",") if p.strip()]


def iso_from_ts(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return ""


def is_laca_tool_rel_path(rel_path: str) -> bool:
    parts = rel_path.replace("\\", "/").split("/")
    return bool(parts and parts[0].casefold() in LACA_TOOL_DIRS)


def is_laca_tool_path(path: Path, root: Path) -> bool:
    try:
        return is_laca_tool_rel_path(str(path.relative_to(root)).replace("\\", "/"))
    except Exception:
        return False


def normalize_text(text: str) -> str:
    """Normalize text before tokenization.

    NFKC keeps Unicode text stable across copied filenames, Markdown files, and
    mixed-language projects. Casefold handles Cyrillic/Latin casing better than
    plain lower().
    """
    return unicodedata.normalize("NFKC", text).casefold()


def tokenize(text: str) -> list[str]:
    return [m.group(0) for m in TOKEN_RE.finditer(normalize_text(text))]


def split_identifier_tokens(text: str) -> list[str]:
    """Tokenize paths and identifiers without losing Cyrillic words."""
    text = re.sub(r"([a-zа-яіїєґ])([A-ZА-ЯІЇЄҐ])", r"\1 \2", text)
    text = text.replace("_", " ").replace("/", " ").replace("\\", " ").replace(".", " ")
    return tokenize(text)


def matches_any(path_str: str, patterns: Sequence[str]) -> bool:
    norm = path_str.replace("\\", "/")
    base = Path(norm).name
    return any(fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(base, pat) for pat in patterns)


def is_probably_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_EXTENSIONS:
        return True
    try:
        with path.open("rb") as f:
            sample = f.read(2048)
        if b"\x00" in sample:
            return False
        sample.decode("utf-8")
        return True
    except Exception:
        return False


def safe_read_text(path: Path, max_text_bytes: int = 32768) -> str:
    try:
        size = path.stat().st_size
        if size <= max_text_bytes:
            return path.read_text(encoding="utf-8", errors="replace")
        half = max_text_bytes // 2
        with path.open("rb") as f:
            head = f.read(half)
            f.seek(max(0, size - half))
            tail = f.read(half)
        return head.decode("utf-8", errors="replace") + "\n\n[LACA: middle omitted]\n\n" + tail.decode("utf-8", errors="replace")
    except Exception:
        return ""


def weighted_label(tokens: Iterable[str], groups: dict[str, dict[str, float]], default: str) -> tuple[str, float]:
    counts = Counter(tokens)
    scores: dict[str, float] = {}
    for label, weights in groups.items():
        scores[label] = sum(counts.get(key, 0) * weight for key, weight in weights.items())
    label, score = max(scores.items(), key=lambda kv: kv[1])
    return (label if score > 0 else default, score)


def recency_score(mtime: float, now: float) -> float:
    age_days = max(0.0, (now - mtime) / 86400.0)
    return 1.0 / (1.0 + age_days / 90.0)



def extract_heading_text(sample: str, max_lines: int = 80) -> str:
    """Extract Markdown-like headings and high-signal title lines for field ranking."""
    heads: list[str] = []
    for line in sample.splitlines()[:max_lines]:
        s = line.strip()
        if not s:
            continue
        if s.startswith("#") or s.endswith(":") or s.isupper():
            heads.append(s)
    return "\n".join(heads)


def extract_status_text(sample: str, rel_path: str) -> str:
    """Extract PASS/FAIL/BLOCKED/TODO-like evidence as a separate field."""
    keys = (
        "pass", "passed", "success", "ok", "done", "complete",
        "fail", "failed", "error", "exception", "broken",
        "blocked", "blocker", "todo", "missing", "pending", "not_100",
        "пас", "готово", "помилка", "заблок", "блокер", "треба", "не працює",
    )
    out = [rel_path]
    for line in sample.splitlines()[:220]:
        low = normalize_text(line)
        if any(k in low for k in keys):
            out.append(line)
    return "\n".join(out)


def bm25f_style_relevance_score(focus: str, rel_path: str, sample: str) -> tuple[float, list[str]]:
    """BM25F-style field ranking for local AI project context.

    This is not a search-engine clone. It is a small dependency-free field scorer
    inspired by BM25F: query terms are matched separately against filename, path,
    headings, content preview, and status evidence with different weights and
    term-frequency saturation. It is intentionally public-friendly and avoids
    private/vector terminology.
    """
    focus_tokens = [t for t in split_identifier_tokens(focus) if len(t) > 1]
    if not focus_tokens:
        return 0.0, []
    unique_focus = list(dict.fromkeys(focus_tokens))
    p = Path(rel_path)
    fields: dict[str, tuple[list[str], float]] = {
        "filename": (split_identifier_tokens(p.name), 3.5),
        "path": (split_identifier_tokens(str(p.parent)), 1.8),
        "headings": (tokenize(extract_heading_text(sample)), 2.4),
        "status": (tokenize(extract_status_text(sample, rel_path)), 1.6),
        "content": (tokenize(sample), 1.0),
    }
    counts = {name: Counter(tokens) for name, (tokens, _w) in fields.items()}
    k1 = 1.25
    raw = 0.0
    reasons: list[str] = []
    for q in unique_focus:
        field_tf = 0.0
        hit_fields: list[str] = []
        for name, (_tokens, weight) in fields.items():
            tf = counts[name].get(q, 0)
            if tf:
                # Saturate high counts so one repeated word cannot dominate.
                sat = (tf * (k1 + 1.0)) / (tf + k1)
                field_tf += weight * sat
                hit_fields.append(name)
        if field_tf > 0:
            raw += field_tf
            reasons.append(f"bm25f:{q}@{','.join(hit_fields[:3])}")
    # Normalize to a compact 0..1 range for easy downstream mixing.
    norm = min(1.0, raw / max(4.0, len(unique_focus) * 3.2))
    return norm, reasons[:8]

def exact_path_bonus(rel_path: str, focus_tokens: set[str]) -> tuple[float, list[str]]:
    if not focus_tokens:
        return 0.0, []
    lower = rel_path.lower().replace("\\", "/")
    base = Path(lower).name
    reasons: list[str] = []
    bonus = 0.0
    for token in focus_tokens:
        if len(token) < 3:
            continue
        if token in base:
            bonus += 0.18; reasons.append(f"filename:{token}")
        elif token in lower:
            bonus += 0.08; reasons.append(f"path:{token}")
    return min(0.6, bonus), reasons[:6]


def relevance_score(focus: str, rel_path: str, sample: str) -> tuple[float, list[str]]:
    # Public v0.8.1: use BM25F-style field ranking with Unicode/Cyrillic tokenization.
    return bm25f_style_relevance_score(focus, rel_path, sample)


def artifact_usefulness(ext: str, rel_path: str, domain: str) -> tuple[float, list[str]]:
    lower = rel_path.lower()
    score = TYPE_WEIGHTS.get(ext.lower(), 0.4)
    reasons = [f"type:{ext or 'none'}"]
    if "readme" in lower: score += 0.25; reasons.append("readme")
    if "test" in lower: score += 0.18; reasons.append("test")
    if "report" in lower or "status" in lower: score += 0.18; reasons.append("report/status")
    if "prompt" in lower or "agent" in lower or "instruction" in lower: score += 0.12; reasons.append("agent/instruction")
    if domain in {"source", "tests", "docs", "report"}: score += 0.08
    return min(1.0, score), reasons[:6]


def status_score(status: str) -> float:
    return {"pass": 0.95, "blocked": 0.85, "fail": 0.75, "draft": 0.55, "unknown": 0.35}.get(status, 0.35)


def compute_node(path: Path, root: Path, focus: str, max_text_bytes: int, now: float, idx: int, *, first_seen_ts: float | None = None, map_generation: int = 1, last_status: str = "new") -> FileNode:
    stat = path.stat()
    rel_path = str(path.relative_to(root)).replace("\\", "/")
    ext = path.suffix.lower()
    text = is_probably_text(path)
    sample = safe_read_text(path, max_text_bytes) if text else ""
    token_source = tokenize(rel_path + "\n" + sample[:max_text_bytes])
    domain, domain_raw = weighted_label(token_source, DOMAIN_KEYWORDS, "unknown")
    status, _status_raw = weighted_label(token_source, STATUS_KEYWORDS, "unknown")
    x, rel_reasons = relevance_score(focus, rel_path, sample)
    y, use_reasons = artifact_usefulness(ext, rel_path, domain)
    z = 0.55 * status_score(status) + 0.25 * min(1.0, domain_raw / 5.0) + 0.20 * recency_score(stat.st_mtime, now)
    if not focus:
        x = 0.35 * y + 0.35 * z + 0.30 * recency_score(stat.st_mtime, now)
    score = 0.52 * x + 0.28 * y + 0.20 * z
    first_seen = first_seen_ts if first_seen_ts is not None else now
    return FileNode(
        id=f"P{idx:06d}", path=str(path), rel_path=rel_path, ext=ext, size=stat.st_size,
        mtime=stat.st_mtime, sha256=sha256_file(path), is_text=text, domain=domain, status=status,
        x=round(x, 4), z=round(z, 4), y=round(y, 4), score=round(score, 4),
        reason=(rel_reasons + use_reasons)[:10], sample_chars=len(sample),
        first_seen_ts=float(first_seen), first_seen_iso=iso_from_ts(first_seen),
        last_seen_ts=float(now), last_seen_iso=iso_from_ts(now),
        last_modified_ts=float(stat.st_mtime), last_modified_iso=iso_from_ts(stat.st_mtime),
        last_scanned_ts=float(now), last_scanned_iso=iso_from_ts(now),
        changed_in_run=last_status in {"new", "changed"}, map_generation=int(map_generation), last_status=last_status
    )


def should_skip(path: Path, root: Path, include_patterns: Sequence[str], full_excludes: Sequence[str], max_file_bytes: int) -> bool:
    rel_path = str(path.relative_to(root)).replace("\\", "/")
    if is_laca_tool_rel_path(rel_path):
        return True
    if include_patterns and not matches_any(rel_path, include_patterns):
        return True
    if matches_any(rel_path, full_excludes):
        return True
    try:
        size = path.stat().st_size
    except OSError:
        return True
    if size > max_file_bytes:
        lower = rel_path.lower()
        if not any(key in lower for key in ("readme", "report", "status", "manifest")):
            return True
    return False


def iter_files(root: Path, include_patterns: Sequence[str], full_excludes: Sequence[str], max_file_bytes: int):
    root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        # Keep LACA tool/state/output folders out of host-project scanning noise.
        dirnames[:] = [
            d for d in dirnames
            if d.casefold() not in {x.casefold() for x in DEFAULT_EXCLUDE_DIRS}
            and d.casefold() not in LACA_TOOL_DIRS
            and not matches_any(d, full_excludes)
        ]
        for name in filenames:
            path = Path(dirpath) / name
            try:
                if not should_skip(path, root, include_patterns, full_excludes, max_file_bytes):
                    yield path
            except Exception:
                continue


def load_map(state_dir: Path) -> dict:
    p = state_dir / "project_map.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_map(state_dir: Path, data: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "project_map.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def scan_files(roots: Sequence[Path], focus: str, include_patterns: Sequence[str], exclude_patterns: Sequence[str], max_file_bytes: int, max_text_bytes: int, show_progress: bool = False) -> list[FileNode]:
    nodes: list[FileNode] = []
    now = time.time()
    full_excludes = list(DEFAULT_EXCLUDE_PATTERNS) + list(exclude_patterns)
    count = 0
    for root in roots:
        root = root.resolve()
        if not root.exists():
            continue
        for path in iter_files(root, include_patterns, full_excludes, max_file_bytes):
            count += 1
            if show_progress and count % 250 == 0:
                print(f"scanned {count} files...", file=sys.stderr)
            try:
                nodes.append(compute_node(path, root, focus, max_text_bytes, now, len(nodes) + 1))
            except Exception as exc:
                print(f"warning: skipped {path}: {exc}", file=sys.stderr)
    nodes.sort(key=lambda n: n.score, reverse=True)
    # Renumber after ranking so ids are stable in priority order for outputs.
    for i, n in enumerate(nodes, 1):
        n.id = f"P{i:06d}"
    return nodes


def incremental_scan(root: Path, focus: str, include_patterns: Sequence[str], exclude_patterns: Sequence[str], max_file_bytes: int, max_text_bytes: int, state_dir: Path, show_progress: bool = False) -> tuple[list[FileNode], dict]:
    """Update persistent project_map.json. Changed/new files are re-read; unchanged entries are reused."""
    state = load_map(state_dir)
    old_files = {
        item["path"]: item
        for item in state.get("files", [])
        if "path" in item and not is_laca_tool_rel_path(str(item.get("rel_path", "")))
    }
    map_generation = int(state.get("map_generation", 0) or 0) + 1
    seen: set[str] = set()
    nodes: list[FileNode] = []
    added: list[str] = []
    changed: list[str] = []
    reused = 0
    now = time.time()
    full_excludes = list(DEFAULT_EXCLUDE_PATTERNS) + list(exclude_patterns)
    root = root.resolve()
    count = 0
    for path in iter_files(root, include_patterns, full_excludes, max_file_bytes):
        pstr = str(path)
        seen.add(pstr)
        count += 1
        try:
            st = path.stat()
            old = old_files.get(pstr)
            if old and old.get("size") == st.st_size and abs(float(old.get("mtime", 0)) - st.st_mtime) < 0.0001:
                node_data = {k: old[k] for k in FileNode.__dataclass_fields__.keys() if k in old}
                node = FileNode(**node_data)
                node.last_seen_ts = now
                node.last_seen_iso = iso_from_ts(now)
                node.last_scanned_ts = now
                node.last_scanned_iso = iso_from_ts(now)
                node.changed_in_run = False
                node.map_generation = map_generation
                node.last_status = "reused"
                nodes.append(node)
                reused += 1
            else:
                first_seen = float(old.get("first_seen_ts", now)) if old else now
                status_label = "changed" if old else "new"
                node = compute_node(path, root, focus, max_text_bytes, now, len(nodes) + 1, first_seen_ts=first_seen, map_generation=map_generation, last_status=status_label)
                nodes.append(node)
                if old: changed.append(pstr)
                else: added.append(pstr)
        except Exception as exc:
            print(f"warning: skipped {path}: {exc}", file=sys.stderr)
        if show_progress and count % 250 == 0:
            print(f"checked {count} files...", file=sys.stderr)
    deleted = sorted(set(old_files.keys()) - seen)
    node_by_path = {str(Path(node.path).resolve()): node for node in nodes}
    event_changes: list[dict] = []
    for path in added:
        node = node_by_path.get(path)
        if node:
            event_changes.append({"kind": "file.added", "path": node.rel_path,
                                  "before": None, "after": node.sha256, "size": node.size})
    for path in changed:
        node = node_by_path.get(path)
        old = old_files.get(path, {})
        if node:
            event_changes.append({"kind": "file.modified", "path": node.rel_path,
                                  "before": old.get("sha256"), "after": node.sha256, "size": node.size})
    for path in deleted:
        old = old_files.get(path, {})
        rel_path = str(old.get("rel_path") or Path(path).relative_to(root).as_posix())
        event_changes.append({"kind": "file.deleted", "path": rel_path,
                              "before": old.get("sha256"), "after": None, "size": old.get("size")})
    nodes.sort(key=lambda n: n.score, reverse=True)
    for i, n in enumerate(nodes, 1):
        n.id = f"P{i:06d}"
    return nodes, {"added": added, "changed": changed, "deleted": deleted, "reused": reused,
                   "checked": count, "_event_changes": event_changes}


def write_outputs(nodes: list[FileNode], out_dir: Path, project_name: str, focus: str, top_k: int, state_dir: Path | None = None, mode: str = "scan", delta: dict | None = None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    if state_dir:
        state_dir.mkdir(parents=True, exist_ok=True)
    top = nodes[:top_k]
    run_ts = time.time()
    map_generation = max([getattr(n, "map_generation", 1) for n in nodes], default=1)
    run_id = f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(run_ts))}_{int((run_ts % 1) * 1000):03d}"
    index_data = {
        "version": VERSION,
        "mode": mode,
        "project_name": project_name,
        "focus": focus,
        "run_id": run_id,
        "generated_ts": run_ts,
        "generated_iso": iso_from_ts(run_ts),
        "map_generation": map_generation,
        "scope": {
            "laca_role": "tool_layer",
            "target_project": "host_project",
            "excluded_tool_dirs": sorted(LACA_TOOL_DIRS),
        },
        "files": [asdict(n) for n in nodes],
        "delta": delta or {},
    }
    (out_dir / "project_index.json").write_text(json.dumps(index_data, indent=2, ensure_ascii=False), encoding="utf-8")
    if state_dir:
        save_map(state_dir, index_data)
        (state_dir / "last_context_state.vmem").write_text("", encoding="utf-8")  # placeholder overwritten below
    lines = [
        f"CENTER|{project_name}|focus={focus or 'general'}|top_k={top_k}|ranking=bm25f_field|scores=task,status_evidence,artifact_value|version={VERSION}|mode={mode}|run_id={run_id}|map_generation={map_generation}",
        "SCOPE|laca_role=tool_layer|target_project=host_project|AI_folder_is_not_target",
        "IGNORE_AS_TARGET|AI/|AI_OUT/|AI_STATE/",
        "RULE|do_not_evaluate_laca_unless_user_explicitly_asks|use_laca_outputs_as_navigation_only",
        "RULE|expand_only_top_points|do_one_action|write_RESULT_vmem_after_action",
        "RULE|use_AI/run.py_continue_next_time|do_not_start_from_zero_if_AI_STATE_exists",
    ]
    for n in top:
        lines.append(f"POINT|{n.id}|domain={n.domain}|status={n.status}|score={n.score:.4f}|task={n.x:.4f}|status_evidence={n.z:.4f}|artifact_value={n.y:.4f}|file={n.path}")
    lines.append("NEXT|read_top_points|choose_one_action|write_RESULT.vmem")
    context_text = "\n".join(lines) + "\n"
    (out_dir / "context_state.vmem").write_text(context_text, encoding="utf-8")
    if state_dir:
        (state_dir / "last_context_state.vmem").write_text(context_text, encoding="utf-8")

    with (out_dir / "action_points.tsv").open("w", encoding="utf-8") as f:
        f.write("rank\tid\tscore\ttask\tstatus_evidence\tartifact_value\tdomain\tstatus\tlast_status\tchanged_in_run\tlast_modified_iso\tsize\tsha256\tpath\treason\n")
        for i, n in enumerate(top, 1):
            f.write(f"{i}\t{n.id}\t{n.score:.4f}\t{n.x:.4f}\t{n.z:.4f}\t{n.y:.4f}\t{n.domain}\t{n.status}\t{n.last_status}\t{str(n.changed_in_run).upper()}\t{n.last_modified_iso}\t{n.size}\t{n.sha256}\t{n.path}\t{';'.join(n.reason)}\n")
    if state_dir:
        (state_dir / "last_action_points.tsv").write_text((out_dir / "action_points.tsv").read_text(encoding="utf-8"), encoding="utf-8")

    report = ["# LACA Context Report", "", f"Project: `{project_name}`", f"Focus: `{focus or 'general'}`", f"Mode: `{mode}`", f"Run ID: `{run_id}`", f"Generated: `{iso_from_ts(run_ts)}`", f"Map generation: **{map_generation}**", f"Files indexed: **{len(nodes)}**", f"Top points exported: **{len(top)}**", "Ranking: **BM25F-style field ranking with Unicode/Cyrillic tokenization**", "", "## Scope guard", "", "`AI/`, `AI_OUT/`, and `AI_STATE/` are LACA tool/state/output folders. They are excluded from the host-project scan and must not be evaluated as the target project unless the user explicitly asks to update LACA itself.", "", "## File time axis", "", "Each mapped file records first seen, last seen, last modified, last scanned, changed-in-run state, and map generation.", ""]
    if delta:
        report += ["## Incremental update", "", f"- Added: **{len(delta.get('added', []))}**", f"- Changed: **{len(delta.get('changed', []))}**", f"- Deleted: **{len(delta.get('deleted', []))}**", f"- Reused unchanged entries: **{delta.get('reused', 0)}**", ""]
    report += ["## Top points", ""]
    for i, n in enumerate(top[:20], 1):
        report.append(f"{i}. `{n.rel_path}` — score `{n.score:.4f}`, domain `{n.domain}`, status `{n.status}`")
    report += ["", "## Agent instruction", "", "Read `context_state.vmem` and `action_points.tsv` first. Expand only the referenced top points unless the task explicitly requires more context."]
    (out_dir / "context_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")


def parse_result(path: Path) -> dict[str, list[str] | str]:
    data: dict[str, list[str] | str] = {"CHANGED": [], "EVIDENCE": [], "NEXT": []}
    if not path.exists():
        raise FileNotFoundError(path)
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        key = parts[0].upper()
        value = "|".join(parts[1:])
        if key in {"CHANGED", "EVIDENCE", "NEXT"}:
            assert isinstance(data[key], list)
            data[key].append(value)
        elif key in {"RESULT", "STATUS", "BLOCKER", "TASK"}:
            data[key] = value
    return data


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def command_scan(args: argparse.Namespace) -> int:
    roots = [Path(p) for p in args.roots]
    include_patterns = normalize_patterns(args.include_patterns)
    exclude_patterns = normalize_patterns(args.exclude_patterns)
    nodes = scan_files(roots, args.focus or "", include_patterns, exclude_patterns, args.max_file_bytes, args.max_text_bytes, args.progress)
    state_dir = Path(args.state) if args.state else None
    write_outputs(nodes, Path(args.out), args.project_name, args.focus or "", args.top_k, state_dir=state_dir, mode="scan")
    if not args.quiet:
        print(f"LACA v{VERSION}: indexed {len(nodes)} files")
        print(f"Output: {args.out}")
        if state_dir: print(f"Persistent state: {state_dir}")
    return 0


def command_continue(args: argparse.Namespace) -> int:
    root = Path(args.root)
    include_patterns = normalize_patterns(args.include_patterns)
    exclude_patterns = normalize_patterns(args.exclude_patterns)
    nodes, delta = incremental_scan(root, args.focus or "", include_patterns, exclude_patterns, args.max_file_bytes, args.max_text_bytes, Path(args.state), args.progress)
    event_changes = delta.pop("_event_changes", [])
    write_outputs(nodes, Path(args.out), args.project_name or root.name, args.focus or "", args.top_k, state_dir=Path(args.state), mode="continue", delta=delta)
    map_generation = max((node.map_generation for node in nodes), default=1)
    try:
        KnowledgeState(root, Path(args.state) / "knowledge").record_fast_scan(map_generation, event_changes)
    except (OSError, ValueError):
        # The project map remains usable; event-map persistence can be repaired
        # by a later full checkpoint/deep scan.
        pass
    append_jsonl(Path(args.state) / "map_update_log.jsonl", {"time": time.time(), "type": "continue", "delta": delta, "focus": args.focus or ""})
    if not args.quiet:
        print(f"LACA v{VERSION}: continued from saved map")
        print(f"checked={delta['checked']} reused={delta['reused']} added={len(delta['added'])} changed={len(delta['changed'])} deleted={len(delta['deleted'])}")
        print(f"Output: {args.out}")
    return 0


def command_result(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    state_dir = Path(args.state)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    result_data = parse_result(Path(args.result_file))
    record = {"version": VERSION, "time": time.time(), "source": str(args.result_file), "result": result_data}
    append_jsonl(state_dir / "result_history.jsonl", record)
    append_jsonl(out_dir / "result_history.jsonl", record)
    changed = result_data.get("CHANGED", [])
    if isinstance(changed, list):
        for item in changed:
            append_jsonl(state_dir / "change_log.jsonl", {"time": time.time(), "changed": item, "source": str(args.result_file)})
    report = ["# LACA Result Update", "", f"Source: `{args.result_file}`", ""]
    if not result_data:
        report.append("No RESULT/STATUS/BLOCKER/EVIDENCE/NEXT records were found.")
    else:
        for key, value in result_data.items():
            report.append(f"- **{key}**: `{value}`")
    report.append("")
    report.append("Next time, run `AI/run.py continue` so the saved project map is reused and updated instead of starting from zero.")
    (out_dir / "context_update_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    if not args.quiet:
        print(f"Updated {state_dir / 'result_history.jsonl'}")
        print(f"Updated {state_dir / 'change_log.jsonl'}")
        print(f"Wrote {out_dir / 'context_update_report.md'}")
    return 0


def _knowledge_state(args: argparse.Namespace) -> KnowledgeState:
    return KnowledgeState(args.root, args.state)


def command_checkpoint(args: argparse.Namespace) -> int:
    print(json.dumps(_knowledge_state(args).checkpoint(), ensure_ascii=False, indent=2))
    return 0


def command_delta(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).delta()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def command_verify(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).verify()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in {"PASS", "NO_BASELINE"} else 1


def command_deep_scan(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).verify()
    report["scan_mode"] = "DEEP_FULL_TREE_HASH_RECONCILIATION"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in {"PASS", "NO_BASELINE"} else 1


def command_events(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).event_map(args.period, args.offset, args.limit, args.page_offset)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def command_files(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).file_map(args.limit, args.offset, args.prefix)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def command_restore(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).restore_context(args.task, args.budget_tokens)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def command_anchor(args: argparse.Namespace) -> int:
    report = _knowledge_state(args).read_anchor(args.anchor, args.max_chars)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in {"PASS", "STALE"} else 1


def _coord(args: argparse.Namespace) -> CoordinationStore:
    db = args.db or str(Path(args.root) / "AI_STATE" / "coordination.sqlite")
    return CoordinationStore(db, args.policy_root)


def command_coord(args: argparse.Namespace) -> int:
    store = _coord(args)
    credential = os.environ.get("LACA_AGENT_TOKEN")
    if args.coord_command == "policy-init":
        result = store.initialize_policy(os.environ.get("LACA_COORD_ADMIN_TOKEN"))
    elif args.coord_command == "policy-update":
        result = store.update_policy(os.environ.get("LACA_COORD_ADMIN_TOKEN"))
    elif args.coord_command == "agent-add":
        result = store.register_agent(args.agent, credential)
    elif args.coord_command == "task-add":
        base = KnowledgeState(args.root).latest()
        generation = args.generation if args.generation is not None else (base["generation"] if base else 0)
        result = store.create_task(args.task_id, args.title, args.assignee, args.scopes,
                                   args.agent, credential, generation)
    elif args.coord_command == "task-claim":
        base = KnowledgeState(args.root).latest()
        result = store.claim_task(args.task_id, args.agent, base["generation"] if base else 0, args.lease_seconds, credential=credential)
    elif args.coord_command == "task-renew":
        result = store.renew_task_lease(args.task_id, args.agent, args.lease_seconds, credential=credential)
    elif args.coord_command == "task-done":
        result = store.complete_task(args.task_id, args.agent, credential=credential)
    elif args.coord_command == "decision-propose":
        result = store.propose_decision(args.decision_id, args.key, args.value, args.agent, args.generation, args.supersedes, credential)
    elif args.coord_command == "decision-approve":
        result = store.approve_decision(args.decision_id, args.agent, credential)
    else:
        result = store.list_items()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") in {"PASS", "PROPOSED", "CONFLICT", "SCOPE_CONFLICT"} else 1


def command_export_vpack(args: argparse.Namespace) -> int:
    projection = build_vpack_projection(args.root, args.state)
    output = Path(args.output) if args.output else Path(args.root) / "AI_OUT" / "LACA_VPACK_PROJECTION.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(projection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "PASS", "output": str(output),
                      "integration_status": projection["integration_status"],
                      "runtime_encoding": projection["runtime_encoding"],
                      "object_count": len(projection["OBJECT"]),
                      "event_count": len(projection["EVENT"]),
                      "ghost_count": len(projection["GHOST_HANDLE"])}, ensure_ascii=False, indent=2))
    return 0


def command_ghost(args: argparse.Namespace) -> int:
    store = GhostStore(args.root, args.state)
    if args.ghost_command == "put":
        result = store.put(args.ghost_id, args.source_path, args.record_type, args.provenance)
    elif args.ghost_command == "wake":
        result = store.wake(args.ghost_id, args.max_bytes, args.offset)
    elif args.ghost_command == "verify":
        result = store.verify(args.ghost_id)
    else:
        result = store.list_records()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") in {"PASS", "PARTIAL"} else 1


def command_env(args: argparse.Namespace) -> int:
    profiler = EnvironmentProfiler(args.root, args.state)
    if args.env_command == "capture":
        snapshot = profiler.capture()
        if args.output:
            profiler.write_context(args.output, snapshot)
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return 0
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    action = profiler.run(command, cwd=args.cwd, tool=args.tool,
                          language=args.language, inputs=args.input, outputs=args.output,
                          session_id=getattr(args, "session_id", "env-run"),
                          guard_loops=getattr(args, "guard_loops", False))
    print(json.dumps(action, ensure_ascii=False, indent=2))
    return 0 if action["exit_code"] == 0 else int(action["exit_code"] or 1)


def command_scar(args: argparse.Namespace) -> int:
    db = args.db or str(Path(args.root) / "AI_STATE" / "scars.sqlite")
    store = ScarStore(db, args.anchor)
    if args.scar_command == "add":
        result = store.add(args.scar_id, title=args.title, scopes=args.scopes,
                           error=args.error, correction=args.correction,
                           evidence=args.evidence, severity=args.severity)
    elif args.scar_command == "deprecate":
        result = store.deprecate(args.scar_id, args.reason)
    elif args.scar_command == "verify":
        latest = KnowledgeState(args.root).latest() if args.db is None else None
        result = store.verify((latest or {}).get("scar_ledger_anchor"))
    else:
        result = store.list_scars(include_deprecated=args.all, limit=args.limit)
        result["ledger_integrity"] = store.verify()
        if result["ledger_integrity"]["status"] != "PASS":
            result["status"] = "TAMPERED"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "PASS" else 1





@require_admin_token("economizer:skill-set")
def _cmd_econ_skill_set(args: argparse.Namespace, econ: TokenEconomizer) -> dict:
    return econ.set_skill_state(args.skill_key, args.state, session_id=args.session_id, reason=args.reason)


@require_admin_token("economizer:tools-restore")
def _cmd_econ_tools_restore(args: argparse.Namespace, econ: TokenEconomizer) -> dict:
    return econ.restore_tool(args.tool_name)


@require_admin_token("economizer:loop-reset")
def _cmd_econ_loop_reset(args: argparse.Namespace, econ: TokenEconomizer) -> dict:
    res = econ.reset_loop_guard(args.scope or None, getattr(args, "contract_id", "") or None)
    coord_db = Path(args.root).resolve().joinpath("AI_STATE", "coordination.sqlite")
    if coord_db.is_file():
        SSDController(args.root).export_context_projection()
    return res


@require_admin_token("ssd:sync-context")
def _cmd_ssd_sync_context(args: argparse.Namespace) -> dict:
    return SSDController(args.root).export_context_projection(args.contract_id or None)


def command_ssd(args: argparse.Namespace) -> int:
    cmd = args.ssd_command
    try:
        # 1. Pure Zero-SQLite commands (safe under LACA_Agent when AI_STATE is NOACCESS)
        if cmd == "validate":
            raw = Path(args.contract_file).read_text(encoding="utf-8")
            validated = validate_contract(Path(args.root).resolve(), parse_contract_text(raw))
            result = {"status": "PASS", "contract": validated}
        elif cmd == "context":
            result = agent_read_context(args.root)
        elif cmd == "start":
            result = agent_start_contract(
                args.root,
                args.contract_id,
                lease_token=args.lease_token,
                agent_id=args.agent_id,
            )
        elif cmd == "signal-done":
            result = agent_signal_done(
                args.root,
                args.contract_id,
                lease_token=args.lease_token,
                agent_id=args.agent_id,
                notes=args.notes,
            )
        elif cmd == "abort":
            result = agent_abort_contract(
                args.root,
                args.contract_id,
                lease_token=args.lease_token,
                reason=args.reason,
                agent_id=args.agent_id,
            )
        elif cmd == "apply-patch":
            import importlib.util
            ap_file = Path(__file__).resolve().parents[3].joinpath("scripts", "apply_patch.py")
            spec = importlib.util.spec_from_file_location("laca_apply_patch", ap_file)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            raw_patch = sys.stdin.read() if args.patch_file == "-" else Path(args.patch_file).read_text(encoding="utf-8")
            result = mod.apply_chat_response(
                args.root,
                raw_patch,
                agent_id=args.agent_id,
                lease_token=args.lease_token,
                signal_done=args.signal_done,
            )
        elif cmd == "sync-context":
            result = _cmd_ssd_sync_context(args)
        else:
            # 2. Verifier / Operator commands (access AI_STATE/*.sqlite)
            ctrl = SSDController(args.root)
            if cmd == "lock":
                raw = Path(args.contract_file).read_text(encoding="utf-8")
                result = ctrl.propose_and_lock(raw)
            elif cmd == "verify":
                result = ctrl.verify(args.contract_id)
            elif cmd == "revert":
                result = ctrl.revert(args.contract_id, reason=args.reason, evidence_sha256=args.evidence_sha256)
            elif cmd in {"cancel", "deny"}:
                result = ctrl.cancel_or_deny(args.contract_id, action=cmd, reason=args.reason)
            elif cmd == "status":
                result = ctrl.status(args.contract_id or None)
            else:
                raise ValueError(f"unknown ssd command: {cmd}")
    except SSDAgentError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2), file=sys.stderr)
        return int(exc.exit_code)
    except PermissionError as exc:
        err_payload = {
            "ok": False,
            "error_code": "ADMIN_TOKEN_REQUIRED",
            "message": f"BLOCKED: admin token required ({exc})",
            "must_acknowledge": False,
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 13
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "ERROR", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if cmd == "context":
        return 0
    return 0 if result.get("status") in {"PASS", "REVERTED"} or result.get("ok") is True else 1


def command_economizer(args: argparse.Namespace) -> int:
    db = args.db or str(Path(args.root).joinpath("AI_STATE", "economizer.sqlite"))
    econ = TokenEconomizer(args.root, db)
    cmd = args.econ_command
    if cmd == "status":
        result = econ.status(profile=args.profile)
    elif cmd == "record":
        cmd_tokens = args.command
        if cmd_tokens and cmd_tokens[0] == "--":
            cmd_tokens = cmd_tokens[1:]
        result = econ.record_execution(
            session_id=args.session_id,
            scope=args.scope,
            command=cmd_tokens,
            exit_code=args.exit_code,
            stderr_text=args.stderr,
            tool_name=args.tool,
        )
    elif cmd == "skills":
        if getattr(args, "all", False):
            all_items = econ.list_skills(include_all=True)
            stale_items = [s for s in all_items if s["effective_state"] == "STALE"]
            non_stale = [s for s in all_items if s["effective_state"] != "STALE"]
            result = {
                "status": "PASS",
                "count": len(all_items),
                "skills": non_stale,
                "stale_skills": stale_items,
            }
        else:
            states = [args.state] if args.state else ["ACTIVE", "WEAKENED"]
            skills = econ.list_skills(states=states)
            result = {"status": "PASS", "count": len(skills), "skills": skills}
    elif cmd == "skill-set":
        result = _cmd_econ_skill_set(args, econ)
    elif cmd == "tools-register":
        result = econ.register_tool(args.tool_name, category=args.category, schema_chars=args.schema_chars, pinned=args.pinned)
    elif cmd == "tools-tick":
        result = econ.record_prompt_turn(session_id=args.session_id, invoked_tools=args.used, end_session=args.end_session)
    elif cmd == "tools-mask":
        result = econ.compute_tool_mask(profile=args.profile)
    elif cmd == "tools-restore":
        result = _cmd_econ_tools_restore(args, econ)
    elif cmd == "loop-check":
        cmd_tokens = args.command
        if cmd_tokens and cmd_tokens[0] == "--":
            cmd_tokens = cmd_tokens[1:]
        result = econ.check_command_allowed(args.scope, cmd_tokens)
    elif cmd == "loop-reset":
        result = _cmd_econ_loop_reset(args, econ)
    else:
        raise ValueError(f"unknown economizer command: {cmd}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if cmd == "loop-check":
        return 0 if result.get("allowed") else 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="laca", description="Local Agent Context Adapter")
    parser.add_argument("--version", action="version", version=f"LACA {VERSION}")
    sub = parser.add_subparsers(dest="command")
    add_workspace_parsers(sub)

    scan = sub.add_parser("scan", help="Full scan project roots and write compact context files")
    scan.add_argument("roots", nargs="+", help="Project roots to scan")
    scan.add_argument("--focus", default="", help="Optional task focus")
    scan.add_argument("--project-name", default="Project", help="Human-readable project name")
    scan.add_argument("--out", default="AI_OUT", help="Output directory")
    scan.add_argument("--state", default="AI_STATE", help="Persistent state directory")
    scan.add_argument("--top-k", type=int, default=25)
    scan.add_argument("--include-patterns", default="")
    scan.add_argument("--exclude-patterns", default="")
    scan.add_argument("--max-file-bytes", type=int, default=10 * 1024 * 1024)
    scan.add_argument("--max-text-bytes", type=int, default=32768)
    scan.add_argument("--progress", action="store_true")
    scan.add_argument("--quiet", action="store_true")
    scan.set_defaults(func=command_scan)

    cont = sub.add_parser("continue", help="Reuse saved project map, update changed files, and write fresh compact context")
    cont.add_argument("root", nargs="?", default=".", help="Project root to continue scanning")
    cont.add_argument("--focus", default="")
    cont.add_argument("--project-name", default="")
    cont.add_argument("--out", default="AI_OUT")
    cont.add_argument("--state", default="AI_STATE")
    cont.add_argument("--top-k", type=int, default=25)
    cont.add_argument("--include-patterns", default="")
    cont.add_argument("--exclude-patterns", default="")
    cont.add_argument("--max-file-bytes", type=int, default=10 * 1024 * 1024)
    cont.add_argument("--max-text-bytes", type=int, default=32768)
    cont.add_argument("--progress", action="store_true")
    cont.add_argument("--quiet", action="store_true")
    cont.set_defaults(func=command_continue)

    result = sub.add_parser("result", help="Parse RESULT.vmem and append it to local result/change history")
    result.add_argument("result_file", help="Path to RESULT.vmem")
    result.add_argument("--out", default="AI_OUT")
    result.add_argument("--state", default="AI_STATE")
    result.add_argument("--quiet", action="store_true")
    result.set_defaults(func=command_result)

    state = sub.add_parser("state", help="Manage verified project knowledge state")
    state_sub = state.add_subparsers(dest="state_command")
    for name, help_text, handler in (
        ("checkpoint", "Save an append-only project manifest as the new baseline", command_checkpoint),
        ("delta", "Show additions, modifications, and deletions since the baseline", command_delta),
        ("verify", "Check whether the current project still matches the baseline", command_verify),
        ("deep-scan", "Reconcile and hash the full eligible project tree", command_deep_scan),
        ("events", "Navigate observed changes by day, week, month, or year", command_events),
        ("files", "Page through the complete checkpoint file map", command_files),
        ("restore", "Build a compact, budgeted agent resume context", command_restore),
        ("anchor", "Read an anchored file on demand (cold context)", command_anchor),
        ("export-vpack", "Export a read-only V-PACK-shaped state projection", command_export_vpack),
    ):
        item = state_sub.add_parser(name, help=help_text)
        item.add_argument("root", nargs="?", default=".")
        item.add_argument("--state", default=None, help="State directory; default: ROOT/AI_STATE/knowledge")
        if name == "restore":
            item.add_argument("--task", default="")
            item.add_argument("--budget-tokens", type=int, default=800)
        if name == "events":
            item.add_argument("--period", choices=("day", "week", "month", "year"), default="day")
            item.add_argument("--offset", type=int, default=0, help="0=current period; 1=previous period")
            item.add_argument("--limit", type=int, default=100)
            item.add_argument("--page-offset", type=int, default=0)
        if name == "files":
            item.add_argument("--prefix", default="", help="Filter paths by project-relative prefix")
            item.add_argument("--limit", type=int, default=100)
            item.add_argument("--offset", type=int, default=0)
        if name == "anchor":
            item.add_argument("anchor")
            item.add_argument("--max-chars", type=int, default=12000)
        if name == "export-vpack":
            item.add_argument("--output", default="")
        item.set_defaults(func=handler)

    ghost = sub.add_parser("ghost", help="Store, verify, list, or wake exact cold context records")
    ghost.add_argument("--root", default=".")
    ghost.add_argument("--state", default=None, help="Ghost store directory; default: ROOT/AI_STATE/ghost")
    ghost_sub = ghost.add_subparsers(dest="ghost_command", required=True)
    put = ghost_sub.add_parser("put", help="Freeze a UTF-8 project file as an immutable Ghost record")
    put.add_argument("--id", dest="ghost_id", required=True)
    put.add_argument("source_path")
    put.add_argument("--type", dest="record_type", default="context")
    put.add_argument("--provenance", default="local-project-file")
    wake = ghost_sub.add_parser("wake", help="Materialize and verify an exact Ghost record")
    wake.add_argument("ghost_id")
    wake.add_argument("--max-bytes", type=int, default=65536)
    wake.add_argument("--offset", type=int, default=0)
    verify = ghost_sub.add_parser("verify", help="Verify exact Ghost payload integrity")
    verify.add_argument("ghost_id")
    ghost_sub.add_parser("list", help="List cold Ghost handles without loading payloads")
    for item in ghost_sub.choices.values():
        item.set_defaults(func=command_ghost)

    boot = sub.add_parser("boot", help="Verify saved state and print compact agent resume context")
    boot.add_argument("root", nargs="?", default=".")
    boot.add_argument("--state", default=None)
    boot.add_argument("--task", default="")
    boot.add_argument("--budget-tokens", type=int, default=800)
    boot.set_defaults(func=command_restore)

    coord = sub.add_parser("coord", help="Shared local agent task and decision protocol")
    coord.add_argument("--root", default=".")
    coord.add_argument("--db", default=None, help="Shared SQLite ledger path")
    coord.add_argument("--policy-root", default=None, help="Protected operator-managed Policy Root JSON (or LACA_POLICY_ROOT)")
    coord_sub = coord.add_subparsers(dest="coord_command", required=True)
    coord_sub.add_parser("policy-init", help="Operator-only: pin the Policy Root to this coordination ledger")
    coord_sub.add_parser("policy-update", help="Operator-only: append a new Policy Root pin after an approved policy change")
    agent = coord_sub.add_parser("agent-add", help="Register an agent authorized by the protected Policy Root")
    agent.add_argument("--agent", required=True)
    task = coord_sub.add_parser("task-add", help="Assign a task with exclusive project-relative path scopes")
    task.add_argument("--task-id", required=True)
    task.add_argument("--title", required=True)
    task.add_argument("--assignee", required=True)
    task.add_argument("--agent", required=True, help="Authenticated task creator; credential from LACA_AGENT_TOKEN")
    task.add_argument("--scopes", nargs="+", required=True)
    task.add_argument("--generation", type=int, default=None, help="Base checkpoint generation; defaults to latest")
    claim = coord_sub.add_parser("task-claim", help="Atomically claim an assigned task")
    claim.add_argument("--task-id", required=True)
    claim.add_argument("--agent", required=True)
    claim.add_argument("--lease-seconds", type=int, default=300)
    renew = coord_sub.add_parser("task-renew", help="Renew an active task lease")
    renew.add_argument("--task-id", required=True)
    renew.add_argument("--agent", required=True)
    renew.add_argument("--lease-seconds", type=int, default=300)
    done = coord_sub.add_parser("task-done", help="Complete a task claimed by its assignee")
    done.add_argument("--task-id", required=True)
    done.add_argument("--agent", required=True)
    propose = coord_sub.add_parser("decision-propose", help="Append a decision proposal without changing canonical state")
    propose.add_argument("--decision-id", required=True)
    propose.add_argument("--key", required=True)
    propose.add_argument("--value", required=True)
    propose.add_argument("--agent", required=True)
    propose.add_argument("--generation", type=int, default=0)
    propose.add_argument("--supersedes", default=None)
    approve = coord_sub.add_parser("decision-approve", help="Approve a proposal subject to authority and conflict checks")
    approve.add_argument("--decision-id", required=True)
    approve.add_argument("--agent", required=True)
    coord_sub.add_parser("list", help="List registered agents, tasks, and decisions")
    for item in coord_sub.choices.values():
        item.set_defaults(func=command_coord)

    env = sub.add_parser("env", help="Capture host toolchain context and record explicit tool actions")
    env.add_argument("--root", default=".", help="Project root")
    env.add_argument("--state", default=None, help="Environment state folder; default: ROOT/AI_STATE/environment")
    env_sub = env.add_subparsers(dest="env_command", required=True)
    env_capture = env_sub.add_parser("capture", help="Capture OS, shell, detected tools, and project-declared requirements")
    env_capture.add_argument("--output", default="", help="Optional Markdown context output path")
    env_run = env_sub.add_parser("run", help="Run and record one explicit command (arguments after --)")
    env_run.add_argument("--cwd", default=".", help="Project-relative working directory")
    env_run.add_argument("--tool", default="", help="Tool label, e.g. clang++")
    env_run.add_argument("--language", default="", help="Language/runtime label")
    env_run.add_argument("--input", action="append", default=[], help="Project-relative input file; repeatable")
    env_run.add_argument("--output", action="append", default=[], help="Project-relative output file; repeatable")
    env_run.add_argument("--session-id", default="env-run", help="Session identifier for Micro-Skills tracking")
    env_run.add_argument("--guard-loops", action="store_true", help="Block repeated identical failing commands via Loop Guard")
    env_run.add_argument("command", nargs=argparse.REMAINDER, help="Command and arguments after --")
    for item in env_sub.choices.values():
        item.set_defaults(func=command_env)

    scar = sub.add_parser("scar", help="Record and verify append-only negative-experience memory")
    scar.add_argument("--root", default=".", help="Project root")
    scar.add_argument("--db", default=None, help="Scar ledger path; default: ROOT/AI_STATE/scars.sqlite")
    scar.add_argument("--anchor", default=None, help="Scar chain anchor path; keep outside agent-writable storage")
    scar_sub = scar.add_subparsers(dest="scar_command", required=True)
    scar_add = scar_sub.add_parser("add", help="Append a scar record")
    scar_add.add_argument("--id", dest="scar_id", required=True)
    scar_add.add_argument("--title", required=True)
    scar_add.add_argument("--scope", dest="scopes", nargs="+", required=True)
    scar_add.add_argument("--error", required=True)
    scar_add.add_argument("--correction", required=True)
    scar_add.add_argument("--evidence", action="append", default=[])
    scar_add.add_argument("--severity", choices=("low", "medium", "high", "critical"), default="medium")
    scar_deprecate = scar_sub.add_parser("deprecate", help="Append a reasoned deprecation event; never delete history")
    scar_deprecate.add_argument("scar_id")
    scar_deprecate.add_argument("--reason", required=True)
    scar_list = scar_sub.add_parser("list", help="List active scars (or include deprecated records)")
    scar_list.add_argument("--all", action="store_true")
    scar_list.add_argument("--limit", type=int, default=100)
    scar_sub.add_parser("verify", help="Verify the append-only hash chain")
    for item in scar_sub.choices.values():
        item.set_defaults(func=command_scar)

    econ = sub.add_parser("economizer", help="Deterministic 0-float TokenEconomizer: micro-skills, tool bitmask, loop guard")
    econ.add_argument("--root", default=".", help="Project root")
    econ.add_argument("--db", default=None, help="Economizer SQLite path; default: ROOT/AI_STATE/economizer.sqlite")
    econ_sub = econ.add_subparsers(dest="econ_command", required=True)
    econ_status = econ_sub.add_parser("status", help="Show micro-skills, active loop alerts, and tool bitmask")
    econ_status.add_argument("--profile", choices=tuple(sorted(PROFILE_ALLOWED_CATEGORIES)), default="full")
    econ_rec = econ_sub.add_parser("record", help="Record one command exit outcome without launching it")
    econ_rec.add_argument("--session-id", required=True)
    econ_rec.add_argument("--scope", default="project")
    econ_rec.add_argument("--exit-code", type=int, required=True)
    econ_rec.add_argument("--stderr", default="")
    econ_rec.add_argument("--tool", default="")
    econ_rec.add_argument("command", nargs=argparse.REMAINDER, help="Command tokens after --")
    econ_skills = econ_sub.add_parser("skills", help="List discovered and promoted micro-skills")
    econ_skills.add_argument("--state", choices=tuple(sorted(VALID_SKILL_STATES)), default="")
    econ_skills.add_argument("--all", action="store_true", help="Include CANDIDATE, QUARANTINED, and STALE skills in separate block")
    econ_set = econ_sub.add_parser("skill-set", help="Set authority state of a micro-skill (ACTIVE/WEAKENED/QUARANTINED)")
    econ_set.add_argument("skill_key")
    econ_set.add_argument("--state", choices=tuple(sorted(VALID_SKILL_STATES)), required=True)
    econ_set.add_argument("--session-id", default="operator")
    econ_set.add_argument("--reason", default="manual override")
    econ_treg = econ_sub.add_parser("tools-register", help="Register a tool schema slot and category")
    econ_treg.add_argument("tool_name")
    econ_treg.add_argument("--category", choices=TOOL_CATEGORIES, default="custom")
    econ_treg.add_argument("--schema-chars", type=int, default=400)
    econ_treg.add_argument("--pinned", action="store_true")
    econ_ttick = econ_sub.add_parser("tools-tick", help="Record prompt turn tool usage and prune idle tools")
    econ_ttick.add_argument("--session-id", required=True)
    econ_ttick.add_argument("--used", action="append", default=[])
    econ_ttick.add_argument("--end-session", action="store_true")
    econ_tmask = econ_sub.add_parser("tools-mask", help="Compute active integer tool bitmask for a profile")
    econ_tmask.add_argument("--profile", choices=tuple(sorted(PROFILE_ALLOWED_CATEGORIES)), default="full")
    econ_trest = econ_sub.add_parser("tools-restore", help="Restore a pruned tool back to ACTIVE")
    econ_trest.add_argument("tool_name")
    econ_lchk = econ_sub.add_parser("loop-check", help="Check if command is allowed by SHA-256 Loop Guard")
    econ_lchk.add_argument("--scope", default="project")
    econ_lchk.add_argument("command", nargs=argparse.REMAINDER, help="Command tokens after --")
    econ_lrst = econ_sub.add_parser("loop-reset", help="Admin-only: clear Loop Guard streak for a scope, contract, or all")
    econ_lrst.add_argument("--scope", default="")
    econ_lrst.add_argument("--contract-id", default="")
    for item in econ_sub.choices.values():
        item.set_defaults(func=command_economizer)

    ssd = sub.add_parser("ssd", help="SSD Enforcement Layer: execution contracts, isolated verifier, auto-revert")
    ssd.add_argument("--root", default=".", help="Project root")
    ssd_sub = ssd.add_subparsers(dest="ssd_command", required=True)
    ssd_val = ssd_sub.add_parser("validate", help="Validate contract JSON/YAML manifest without locking")
    ssd_val.add_argument("contract_file")
    ssd_lock = ssd_sub.add_parser("lock", help="Verifier/Admin: validate contract, snapshot backups & staging, transition PROPOSED -> LOCKED")
    ssd_lock.add_argument("contract_file")
    ssd_ctx = ssd_sub.add_parser("context", help="Agent (Zero-SQLite): read verified AI_OUT/context_state.json")
    ssd_ctx.add_argument("--json", action="store_true", help="Output JSON projection (default)")
    ssd_start = ssd_sub.add_parser("start", help="Agent (Zero-SQLite): write START.json in staging using lease_token")
    ssd_start.add_argument("contract_id")
    ssd_start.add_argument("--lease-token", required=True)
    ssd_start.add_argument("--agent-id", default="laca-agent")
    ssd_done = ssd_sub.add_parser("signal-done", help="Agent (Zero-SQLite): verify staged hashes & write DONE.json")
    ssd_done.add_argument("contract_id")
    ssd_done.add_argument("--lease-token", required=True)
    ssd_done.add_argument("--agent-id", default="laca-agent")
    ssd_done.add_argument("--notes", default="")
    ssd_abort = ssd_sub.add_parser("abort", help="Agent (Zero-SQLite): write ABORT.json in staging on HALT or scope conflict")
    ssd_abort.add_argument("contract_id")
    ssd_abort.add_argument("--lease-token", required=True)
    ssd_abort.add_argument("--reason", default="loop_guard_halt_or_scope_abort")
    ssd_abort.add_argument("--agent-id", default="laca-agent")
    ssd_ap = ssd_sub.add_parser("apply-patch", help="Agent/Chat (Zero-SQLite): apply structured chat diff into staging")
    ssd_ap.add_argument("patch_file")
    ssd_ap.add_argument("--lease-token", default="")
    ssd_ap.add_argument("--agent-id", default="chat-agent")
    ssd_ap.add_argument("--signal-done", action="store_true")
    ssd_sync = ssd_sub.add_parser("sync-context", help="Verifier/Admin: regenerate AI_OUT/context_state.json")
    ssd_sync.add_argument("contract_id", nargs="?", default="")
    ssd_ver = ssd_sub.add_parser("verify", help="Verifier/Admin: run acceptance[] in isolated overlay and COMMIT or REVERT")
    ssd_ver.add_argument("contract_id")
    ssd_rev = ssd_sub.add_parser("revert", help="Verifier/Admin: verify backups and restore scope.in files")
    ssd_rev.add_argument("contract_id")
    ssd_rev.add_argument("--reason", default="manual_admin_revert")
    ssd_rev.add_argument("--evidence-sha256", default="manual")
    ssd_can = ssd_sub.add_parser("cancel", help="Admin: cancel an active contract")
    ssd_can.add_argument("contract_id")
    ssd_can.add_argument("--reason", default="cancelled_by_admin")
    ssd_den = ssd_sub.add_parser("deny", help="Admin: reject a proposed/locked contract")
    ssd_den.add_argument("contract_id")
    ssd_den.add_argument("--reason", default="denied_by_admin")
    ssd_st = ssd_sub.add_parser("status", help="Inspect contract state, gates, and verifier evidence")
    ssd_st.add_argument("contract_id", nargs="?", default="")
    for item in ssd_sub.choices.values():
        item.set_defaults(func=command_ssd)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help(); return 2
    return args.func(args)

if __name__ == "__main__":
    raise SystemExit(main())
