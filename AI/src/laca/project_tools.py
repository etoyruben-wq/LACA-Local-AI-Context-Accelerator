from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable


@dataclass(slots=True)
class TaskCandidate:
    path: str
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MergeReport:
    merged: dict[str, Any]
    conflicts: list[dict[str, Any]]
    strategy: str


class AdvancedCodeAnalyzer:
    def analyze(self, root: str | Path) -> dict[str, Any]:
        root = Path(root).resolve()
        files = sorted(root.rglob("*.py"))
        dependency_graph: dict[str, set[str]] = defaultdict(set)
        functions: list[dict[str, Any]] = []
        classes: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []

        for path in files:
            try:
                source = path.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
                tree = ast.parse(source)
            except Exception as exc:
                errors.append({"path": str(path), "error": str(exc)})
                continue

            module = self._module_name(root, path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        dependency_graph[module].add(alias.name)
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        dependency_graph[module].add(node.module)
                elif isinstance(
                    node,
                    (ast.FunctionDef, ast.AsyncFunctionDef),
                ):
                    functions.append(
                        {
                            "module": module,
                            "name": node.name,
                            "line": node.lineno,
                            "complexity": self._complexity(node),
                        }
                    )
                elif isinstance(node, ast.ClassDef):
                    classes.append(
                        {
                            "module": module,
                            "name": node.name,
                            "line": node.lineno,
                            "base_count": len(node.bases),
                        }
                    )

        return {
            "root": str(root),
            "python_files": len(files),
            "dependency_graph": {
                source: sorted(targets)
                for source, targets in dependency_graph.items()
            },
            "functions": functions,
            "classes": classes,
            "parse_errors": errors,
        }

    @staticmethod
    def _complexity(node: ast.AST) -> int:
        branch_types = (
            ast.If,
            ast.For,
            ast.AsyncFor,
            ast.While,
            ast.Try,
            ast.With,
            ast.AsyncWith,
            ast.BoolOp,
            ast.IfExp,
            ast.comprehension,
            ast.Match,
        )
        return 1 + sum(
            isinstance(child, branch_types)
            for child in ast.walk(node)
        )

    @staticmethod
    def _module_name(root: Path, path: Path) -> str:
        return ".".join(
            path.relative_to(root).with_suffix("").parts
        )


def collect_project_metrics(root: str | Path) -> dict[str, Any]:
    root = Path(root)
    analysis = AdvancedCodeAnalyzer().analyze(root)
    loc = 0
    comment_lines = 0
    blank_lines = 0
    text_bytes = 0

    for path in root.rglob("*.py"):
        text = path.read_text(
            encoding="utf-8",
            errors="replace",
        )
        text_bytes += len(text.encode("utf-8"))
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                blank_lines += 1
            elif stripped.startswith("#"):
                comment_lines += 1
            else:
                loc += 1

    complexities = [
        function["complexity"]
        for function in analysis["functions"]
    ]

    return {
        "python_files": analysis["python_files"],
        "loc": loc,
        "comment_lines": comment_lines,
        "blank_lines": blank_lines,
        "text_bytes": text_bytes,
        "function_count": len(analysis["functions"]),
        "class_count": len(analysis["classes"]),
        "average_complexity": (
            sum(complexities) / len(complexities)
            if complexities
            else 0.0
        ),
        "maximum_complexity": max(complexities, default=0),
        "parse_error_count": len(analysis["parse_errors"]),
    }


class SmartTaskPrioritizer:
    def prioritize(
        self,
        root: str | Path,
    ) -> list[TaskCandidate]:
        root = Path(root)
        analysis = AdvancedCodeAnalyzer().analyze(root)
        inbound: dict[str, int] = {}
        for targets in analysis["dependency_graph"].values():
            for target in targets:
                inbound[target] = inbound.get(target, 0) + 1

        candidates: list[TaskCandidate] = []
        for path in sorted(root.rglob("*.py")):
            text = path.read_text(
                encoding="utf-8",
                errors="replace",
            )
            relative_module = ".".join(
                path.relative_to(root).with_suffix("").parts
            )
            todo_count = (
                text.count("TODO")
                + text.count("FIXME")
                + text.count("XXX")
            )
            centrality = inbound.get(relative_module, 0)
            line_count = len(text.splitlines())
            size_pressure = max(0.0, line_count - 400) / 400.0
            score = (
                todo_count * 3.0
                + centrality * 2.0
                + size_pressure
            )
            reasons: list[str] = []
            if todo_count:
                reasons.append(
                    f"{todo_count} TODO/FIXME/XXX markers"
                )
            if centrality:
                reasons.append(
                    f"{centrality} inbound dependencies"
                )
            if size_pressure:
                reasons.append(
                    f"large module ({line_count} lines)"
                )
            if score > 0.0:
                candidates.append(
                    TaskCandidate(
                        path=str(path),
                        score=score,
                        reasons=reasons,
                    )
                )
        return sorted(
            candidates,
            key=lambda item: item.score,
            reverse=True,
        )


class ContextOptimizer:
    def optimize(
        self,
        text: str,
        max_chars: int = 4000,
    ) -> dict[str, Any]:
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        if len(text) <= max_chars:
            return {
                "text": text,
                "original_chars": len(text),
                "final_chars": len(text),
                "compression": 1.0,
            }

        sentences = re.split(
            r"(?<=[.!?])\s+|\n+",
            text,
        )
        words = [
            word.casefold()
            for word in re.findall(
                r"\w+",
                text,
                flags=re.UNICODE,
            )
        ]
        frequency = Counter(words)
        scored: list[tuple[float, int, str]] = []

        for index, sentence in enumerate(sentences):
            sentence = sentence.strip()
            if not sentence:
                continue
            tokens = [
                word.casefold()
                for word in re.findall(
                    r"\w+",
                    sentence,
                    flags=re.UNICODE,
                )
            ]
            score = sum(
                frequency[token]
                for token in tokens
            ) / max(1, len(tokens))
            if re.search(
                r"\b(ERROR|FAIL|PASS|TODO|WARNING|IMPORTANT)\b",
                sentence,
                flags=re.IGNORECASE,
            ):
                score *= 1.5
            scored.append((score, index, sentence))

        chosen: list[tuple[int, str]] = []
        used = 0
        for _, index, sentence in sorted(
            scored,
            reverse=True,
        ):
            extra = len(sentence) + 1
            if used + extra <= max_chars:
                chosen.append((index, sentence))
                used += extra

        chosen.sort()
        output = "\n".join(
            sentence
            for _, sentence in chosen
        )
        return {
            "text": output,
            "original_chars": len(text),
            "final_chars": len(output),
            "compression": (
                len(output) / max(1, len(text))
            ),
        }


class StateMerger:
    def merge(
        self,
        base: dict[str, Any],
        branches: list[dict[str, Any]],
        strategy: str = "latest",
    ) -> MergeReport:
        if strategy not in {"latest", "preserve", "list"}:
            raise ValueError(f"unknown strategy: {strategy}")
        merged = deepcopy(base)
        conflicts: list[dict[str, Any]] = []
        for branch_index, branch in enumerate(branches):
            self._merge_dict(
                merged,
                branch,
                conflicts,
                (),
                branch_index,
                strategy,
            )
        return MergeReport(
            merged=merged,
            conflicts=conflicts,
            strategy=strategy,
        )

    def _merge_dict(
        self,
        target: dict[str, Any],
        source: dict[str, Any],
        conflicts: list[dict[str, Any]],
        path: tuple[str, ...],
        branch_index: int,
        strategy: str,
    ) -> None:
        for key, value in source.items():
            current_path = path + (str(key),)
            if key not in target:
                target[key] = deepcopy(value)
            elif (
                isinstance(target[key], dict)
                and isinstance(value, dict)
            ):
                self._merge_dict(
                    target[key],
                    value,
                    conflicts,
                    current_path,
                    branch_index,
                    strategy,
                )
            elif target[key] != value:
                conflicts.append(
                    {
                        "path": ".".join(current_path),
                        "existing": target[key],
                        "incoming": value,
                        "branch_index": branch_index,
                    }
                )
                if strategy == "latest":
                    target[key] = deepcopy(value)
                elif strategy == "list":
                    existing = (
                        target[key]
                        if isinstance(target[key], list)
                        else [target[key]]
                    )
                    incoming = (
                        value
                        if isinstance(value, list)
                        else [value]
                    )
                    target[key] = list(
                        dict.fromkeys(existing + incoming)
                    )


DEFAULT_REQUIRED = {
    "README.md",
    "AI",
}

DEFAULT_FORBIDDEN_PATTERNS = [
    r"(?i)automatic_model_download\s*=\s*true",
    r"(?i)telemetry\s*=\s*true",
    r"(?i)network\s*=\s*true",
]


class ProjectGuardV2:
    def audit(
        self,
        root: str | Path,
        required: set[str] | None = None,
        forbidden_patterns: list[str] | None = None,
        max_file_bytes: int = 5_000_000,
        exclude_patterns: Iterable[str] = (),
    ) -> dict[str, Any]:
        root = Path(root)
        required = required or DEFAULT_REQUIRED
        forbidden_patterns = (
            forbidden_patterns
            or DEFAULT_FORBIDDEN_PATTERNS
        )
        failures: list[dict[str, Any]] = []

        for name in required:
            if not (root / name).exists():
                failures.append(
                    {
                        "type": "missing_required",
                        "path": name,
                    }
                )

        for path in root.rglob("*"):
            if not path.is_file():
                continue
            relative = str(
                path.relative_to(root)
            ).replace("\\", "/")
            if any(
                fnmatch.fnmatch(relative, pattern)
                for pattern in exclude_patterns
            ):
                continue
            if path.stat().st_size > max_file_bytes:
                failures.append(
                    {
                        "type": "oversized_file",
                        "path": relative,
                        "size": path.stat().st_size,
                    }
                )
            if path.suffix.lower() in {
                ".py",
                ".md",
                ".toml",
                ".json",
                ".txt",
                ".yml",
                ".yaml",
            }:
                text = path.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
                for pattern in forbidden_patterns:
                    if re.search(pattern, text):
                        failures.append(
                            {
                                "type": "forbidden_pattern",
                                "path": relative,
                                "pattern": pattern,
                            }
                        )
        return {
            "status": (
                "PASS"
                if not failures
                else "FAIL"
            ),
            "failure_count": len(failures),
            "failures": failures,
        }


def build_manifest(root: str | Path) -> dict[str, Any]:
    root = Path(root)
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = str(
            path.relative_to(root)
        ).replace("\\", "/")
        digest = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        files[relative] = digest
    return {
        "root": str(root.resolve()),
        "files": files,
        "file_count": len(files),
    }


def generate_changelog(
    old_manifest: dict[str, Any],
    new_manifest: dict[str, Any],
) -> str:
    old_files = old_manifest.get("files", {})
    new_files = new_manifest.get("files", {})
    added = sorted(set(new_files) - set(old_files))
    removed = sorted(set(old_files) - set(new_files))
    changed = sorted(
        path
        for path in set(old_files) & set(new_files)
        if old_files[path] != new_files[path]
    )

    lines = ["# Generated changelog", ""]
    for title, items in (
        ("Added", added),
        ("Changed", changed),
        ("Removed", removed),
    ):
        lines.append(f"## {title}")
        if items:
            lines.extend(
                f"- `{item}`"
                for item in items
            )
        else:
            lines.append("- None")
        lines.append("")
    return "\n".join(lines)


def write_json(
    path: str | Path,
    payload: Any,
) -> None:
    Path(path).write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
