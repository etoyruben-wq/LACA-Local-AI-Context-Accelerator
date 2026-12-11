from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def build(root: Path, output: Path) -> dict:
    root = root.resolve()
    output = output.resolve()
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.resolve() == output:
            continue
        rel = path.relative_to(root).as_posix()
        files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"schema_version": 1, "file_count": len(files), "files": files}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--output", default="reports/BUILD_CONTENT_MANIFEST.json")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    root = Path(args.root)
    output = Path(args.output)
    manifest = build(root, output)
    if args.verify:
        recorded = json.loads(output.read_text(encoding="utf-8"))
        if recorded != manifest:
            print(json.dumps({"status": "FAIL", "expected_file_count": recorded.get("file_count"),
                              "actual_file_count": manifest["file_count"]}, indent=2))
            return 1
        print(json.dumps({"status": "PASS", "file_count": manifest["file_count"]}, indent=2))
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": "PASS", "output": str(output), "file_count": manifest["file_count"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
