from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "AI" / "src"))

from laca.workspace import ProjectRegistry, ProjectWorkspace, benchmark_repeated_context  # noqa: E402


def run_demo() -> dict:
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        root = base / "sample-project"
        (root / "src").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "README.md").write_text(
            "# Sample Project\n\n" + ("This project has intentionally repetitive background context. " * 160) + "\n",
            encoding="utf-8",
        )
        (root / "src" / "calculator.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (root / "tests" / "test_calculator.py").write_text(
            "from src.calculator import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

        registry = ProjectRegistry(base / "registry")
        passport = registry.register(root, name="Sample Calculator", aliases=["calc"], project_id="demo-calculator")
        registry.use("calc")
        workspace = ProjectWorkspace(root, project_id=passport["project_id"], project_name=passport["name"])
        workspace.initialize()
        spec = workspace.create_spec(
            "calculator-core",
            "Calculator core requirements",
            "Add subtraction without breaking addition.",
            [
                {"requirement_id": "REQ-001", "text": "Addition remains correct", "acceptance": ["test_add passes"]},
                {"requirement_id": "REQ-002", "text": "Add subtraction", "acceptance": ["sub(5, 3) == 2"]},
            ],
            actor="demo-human",
        )
        workspace.accept_spec(spec["spec_id"], actor="demo-reviewer")
        workspace.set_feature("F-SUB", title="Subtraction", status="PROPOSED", requirement_ids=["REQ-002"])
        workspace.add_skill_profile(
            "python-unit-test", version="1.0", scope="project", provenance="tests/test_calculator.py",
            compatibility={"python": ">=3.10"},
        )
        workspace.add_recipe(
            "unit-tests", command=["python", "-m", "unittest", "discover"],
            inputs=["src/calculator.py", "tests/test_calculator.py"], description="Demo test recipe",
        )
        verification = workspace.record_verification("unit-tests", exit_code=0, evidence=["demo-declared-pass"])
        workspace.render_cards()

        proposal = workspace.propose_changes(
            {"src/calculator.py": "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n"},
            actor="demo-agent", spec_id="calculator-core", requirement_ids=["REQ-002"],
            reason="implement accepted subtraction requirement", authorized_scopes=["src"],
        )
        validation = workspace.validate_transaction(
            proposal["transaction_id"], validator="demo-reviewer",
            checks=[{"name": "review", "status": "PASS"}],
        )
        commit = workspace.commit_transaction(proposal["transaction_id"])
        workspace.set_feature(
            "F-SUB", title="Subtraction", status="IMPLEMENTED", requirement_ids=["REQ-002"],
            evidence=[proposal["transaction_id"]], reason="validated demo commit",
        )
        workspace.render_cards()
        benchmark = benchmark_repeated_context(
            workspace,
            ["resume subtraction implementation", "verify calculator requirements", "prepare next exact action"],
        )
        return {
            "status": "PASS",
            "project_id": passport["project_id"],
            "registry_count": registry.list_projects()["count"],
            "spec_revision": spec["revision"],
            "verification_status": verification["status"],
            "validation_status": validation["status"],
            "commit_status": commit["status"],
            "committed_file_sha256": __import__("hashlib").sha256(
                (root / "src" / "calculator.py").read_bytes()
            ).hexdigest(),
            "benchmark": benchmark,
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    report = run_demo()
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
