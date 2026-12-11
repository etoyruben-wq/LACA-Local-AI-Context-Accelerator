from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "AI" / "src"))

from laca.workspace import ProjectWorkspace  # noqa: E402


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev4-source", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    dev4 = Path(args.dev4_source).resolve()
    output = Path(args.output).resolve()
    old_code = r'''
import sys
from pathlib import Path
from laca.workspace import ProjectWorkspace
root=Path(sys.argv[1]); root.mkdir(parents=True)
ws=ProjectWorkspace(root); ws.initialize()
(root/'input.txt').write_text('dev4 input',encoding='utf-8')
(root/'output.json').write_text('{"dev":4}',encoding='utf-8')
ws.add_recipe('legacy-recipe',command=['legacy-tool'],inputs=['input.txt'],outputs=['output.json'])
ws.record_verification('legacy-recipe',exit_code=0,evidence=['output.json'])
(root/'unchanged.txt').write_text('preserve me',encoding='utf-8')
'''
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        original = base / "created-by-dev4"
        copied = base / "copied-dev4-state"
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(dev4 / "AI" / "src")
        created = subprocess.run([sys.executable, "-B", "-c", old_code, str(original)],
                                 env=environment, text=True, capture_output=True)
        if created.returncode:
            raise RuntimeError(f"dev4 state creation failed: {created.stderr}")
        shutil.copytree(original, copied)
        preserved_before = digest(copied / "unchanged.txt")
        ws = ProjectWorkspace(copied)
        ws.initialize()
        legacy = ws.stale_verifications()
        legacy_unknown = len(legacy) == 1 and legacy[0]["status"] == "UNKNOWN"
        attempt = ws.begin_verification("legacy-recipe", environment={"migration": "dev4-to-dev5"})
        upgraded = ws.record_verification("legacy-recipe", exit_code=0, attempt_id=attempt["attempt_id"],
                                          evidence=["output.json"])
        tx = ws.propose_changes({"migration-result.txt": "dev5 commit"})["transaction_id"]
        ws.validate_transaction(tx)
        committed = ws.commit_transaction(tx)
        checks = {
            "dev4_process_exit_code": created.returncode,
            "copied_state_opened": ws.status()["status"] == "PASS",
            "legacy_output_fingerprint_status": "UNKNOWN" if legacy_unknown else "UNEXPECTED",
            "fresh_observed_run_status": upgraded["status"],
            "legacy_stale_after_fresh_run": ws.stale_verifications(),
            "new_transaction_status": committed["status"],
            "unchanged_file_preserved": preserved_before == digest(copied / "unchanged.txt"),
            "reverse_graph_edges": ws.verification_graph()["edges"],
        }
        passed = (legacy_unknown and upgraded["status"] == "PASS" and not ws.stale_verifications()
                  and committed["status"] == "COMMITTED" and checks["unchanged_file_preserved"])
        report = {
            "status": "PASS" if passed else "FAIL",
            "scenario": "actual copied dev4 workspace state opened and advanced by dev5",
            "platform": platform.platform(),
            "python": sys.version,
            "dev4_source": str(dev4),
            "dev5_source": str(ROOT),
            "checks": checks,
            "limits": ["Migration is non-destructive; legacy output-less records remain UNKNOWN until an observed dev5 run."],
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
