from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

TEXT_EXTENSIONS = {
    ".py",
    ".md",
    ".toml",
    ".json",
    ".txt",
    ".yml",
    ".yaml",
    ".ini",
    ".cfg",
    ".bat",
    ".ps1",
    ".sh",
    ".cpp",
    ".hpp",
    ".h",
    ".c",
}


def audit_public_tree(
    root: str | Path,
    denylist: dict[str, Any],
) -> dict[str, Any]:
    root = Path(root)
    terms = [
        str(term)
        for term in denylist.get("terms", [])
    ]
    patterns = [
        re.compile(
            str(pattern),
            re.IGNORECASE,
        )
        for pattern in denylist.get("patterns", [])
    ]
    findings: list[dict[str, str]] = []

    for path in root.rglob("*"):
        if (
            not path.is_file()
            or path.suffix.lower() not in TEXT_EXTENSIONS
        ):
            continue
        relative = str(
            path.relative_to(root)
        ).replace("\\", "/")
        text = path.read_text(
            encoding="utf-8",
            errors="replace",
        )

        for term in terms:
            if term.casefold() in text.casefold():
                findings.append(
                    {
                        "path": relative,
                        "kind": "term",
                        "value": term,
                    }
                )
        for pattern in patterns:
            if pattern.search(text):
                findings.append(
                    {
                        "path": relative,
                        "kind": "pattern",
                        "value": pattern.pattern,
                    }
                )

    return {
        "status": (
            "PASS"
            if not findings
            else "FAIL"
        ),
        "finding_count": len(findings),
        "findings": findings,
        "note": (
            "Automated scanning cannot replace "
            "Founder manual review."
        ),
    }


def load_denylist(
    path: str | Path,
) -> dict[str, Any]:
    return json.loads(
        Path(path).read_text(
            encoding="utf-8",
        )
    )
