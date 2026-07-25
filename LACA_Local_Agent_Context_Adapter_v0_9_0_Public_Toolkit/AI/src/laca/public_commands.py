from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

from .evidence_graph import (
    EvidenceNode,
    EvidenceRelation,
    TypedEvidenceGraph,
)
from .project_tools import (
    AdvancedCodeAnalyzer,
    ContextOptimizer,
    ProjectGuardV2,
    SmartTaskPrioritizer,
    StateMerger,
    build_manifest,
    collect_project_metrics,
    generate_changelog,
)
from .public_audit import audit_public_tree, load_denylist
from .retrieval import (
    DeterministicTestEmbeddingBackend,
    EvidenceQuery,
    LACAEvidenceIndex,
    load_records_json,
    response_to_dict,
)


def print_json(payload) -> None:
    print(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
    )


def cmd_retrieval_init(args: argparse.Namespace) -> int:
    index = LACAEvidenceIndex.open(args.database)
    print_json(index.status())
    index.close()
    return 0


def cmd_retrieval_add(args: argparse.Namespace) -> int:
    records = load_records_json(args.records_json)
    backend = (
        DeterministicTestEmbeddingBackend()
        if args.test_vectors
        else None
    )
    index = LACAEvidenceIndex.open(
        args.database,
        vector_backend=backend,
    )
    count = index.add_records(records)
    print_json(
        {
            "status": "PASS",
            "added_or_updated": count,
            "database": str(Path(args.database).resolve()),
            "vector_backend": (
                backend.health_check()
                if backend
                else None
            ),
        }
    )
    index.close()
    return 0


def cmd_retrieval_search(args: argparse.Namespace) -> int:
    backend = (
        DeterministicTestEmbeddingBackend()
        if args.test_vectors
        else None
    )
    index = LACAEvidenceIndex.open(
        args.database,
        vector_backend=backend,
    )
    if backend:
        index.rebuild_vectors()
    response = index.search(
        EvidenceQuery(
            text=args.query,
            language=args.language,
            maximum_results=args.limit,
            minimum_score=args.minimum_score,
            allow_vector=args.test_vectors,
        )
    )
    print_json(response_to_dict(response))
    index.close()
    return 0 if response.status in {"OK", "ABSTAIN"} else 1


def cmd_retrieval_status(args: argparse.Namespace) -> int:
    backend = (
        DeterministicTestEmbeddingBackend()
        if args.test_vectors
        else None
    )
    index = LACAEvidenceIndex.open(
        args.database,
        vector_backend=backend,
    )
    print_json(index.status())
    index.close()
    return 0


def cmd_analyze_code(args: argparse.Namespace) -> int:
    print_json(
        AdvancedCodeAnalyzer().analyze(args.root)
    )
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    print_json(collect_project_metrics(args.root))
    return 0


def cmd_prioritize(args: argparse.Namespace) -> int:
    items = SmartTaskPrioritizer().prioritize(args.root)
    print_json([asdict(item) for item in items])
    return 0


def cmd_optimize_context(args: argparse.Namespace) -> int:
    text = Path(args.input).read_text(
        encoding="utf-8",
        errors="replace",
    )
    report = ContextOptimizer().optimize(
        text,
        max_chars=args.max_chars,
    )
    if args.output:
        Path(args.output).write_text(
            report["text"],
            encoding="utf-8",
        )
    print_json(report)
    return 0


def cmd_merge_state(args: argparse.Namespace) -> int:
    base = json.loads(
        Path(args.base).read_text(
            encoding="utf-8",
        )
    )
    branches = [
        json.loads(
            Path(path).read_text(
                encoding="utf-8",
            )
        )
        for path in args.branches
    ]
    report = StateMerger().merge(
        base,
        branches,
        strategy=args.strategy,
    )
    payload = asdict(report)
    if args.output:
        Path(args.output).write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print_json(payload)
    return 0


def cmd_guard_v2(args: argparse.Namespace) -> int:
    required = set(args.required.split(",")) if args.required else None
    report = ProjectGuardV2().audit(
        args.root,
        required=required,
        max_file_bytes=args.max_file_bytes,
        exclude_patterns=[
            pattern.strip()
            for pattern in args.exclude_patterns.split(",")
            if pattern.strip()
        ],
    )
    print_json(report)
    return 0 if report["status"] == "PASS" else 1


def cmd_manifest(args: argparse.Namespace) -> int:
    manifest = build_manifest(args.root)
    if args.output:
        Path(args.output).write_text(
            json.dumps(
                manifest,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print_json(manifest)
    return 0


def cmd_changelog(args: argparse.Namespace) -> int:
    old_manifest = json.loads(
        Path(args.old_manifest).read_text(
            encoding="utf-8",
        )
    )
    new_manifest = json.loads(
        Path(args.new_manifest).read_text(
            encoding="utf-8",
        )
    )
    text = generate_changelog(
        old_manifest,
        new_manifest,
    )
    if args.output:
        Path(args.output).write_text(
            text,
            encoding="utf-8",
        )
    print(text)
    return 0


def cmd_public_audit(args: argparse.Namespace) -> int:
    denylist = load_denylist(args.denylist)
    report = audit_public_tree(
        args.root,
        denylist,
    )
    if args.output:
        Path(args.output).write_text(
            json.dumps(
                report,
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print_json(report)
    return 0 if report["status"] == "PASS" else 1


def cmd_toolkit_benchmark(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as temp_dir:
        database = Path(temp_dir) / "evidence.db"
        index = LACAEvidenceIndex.open(
            database,
            vector_backend=DeterministicTestEmbeddingBackend(),
        )
        from .retrieval import EvidenceRecord

        index.add_records(
            [
                EvidenceRecord(
                    record_id="record-a",
                    content=(
                        "A bounded parser checks length "
                        "before copying data."
                    ),
                    source_id="manual",
                ),
                EvidenceRecord(
                    record_id="record-b",
                    content=(
                        "A stale record must not remain active."
                    ),
                    source_id="policy",
                    status="superseded",
                ),
            ]
        )
        response = index.search(
            EvidenceQuery(
                "bounded parser",
                maximum_results=5,
                allow_vector=True,
            )
        )
        health = index.status()
        index.close()
        report = {
            "status": (
                "PASS"
                if response.status == "OK"
                and len(response.results) >= 1
                and health["status"] == "HEALTHY"
                else "FAIL"
            ),
            "search_status": response.status,
            "result_count": len(response.results),
            "health": health,
            "vector_semantic_quality_validated": False,
        }
        print_json(report)
        return 0 if report["status"] == "PASS" else 1


def add_public_tool_parsers(sub) -> None:
    parser = sub.add_parser(
        "retrieval-init",
        help="Create or verify the local evidence database",
    )
    parser.add_argument("database")
    parser.set_defaults(func=cmd_retrieval_init)

    parser = sub.add_parser(
        "retrieval-add",
        help="Add JSON evidence records to the local index",
    )
    parser.add_argument("database")
    parser.add_argument("records_json")
    parser.add_argument(
        "--test-vectors",
        action="store_true",
        help=(
            "Use deterministic plumbing vectors. "
            "This is not a semantic embedding model."
        ),
    )
    parser.set_defaults(func=cmd_retrieval_add)

    parser = sub.add_parser(
        "retrieval-search",
        help="Search local evidence with governance gates",
    )
    parser.add_argument("database")
    parser.add_argument("query")
    parser.add_argument("--language", default="und")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--minimum-score", type=float, default=0.0)
    parser.add_argument("--test-vectors", action="store_true")
    parser.set_defaults(func=cmd_retrieval_search)

    parser = sub.add_parser(
        "retrieval-status",
        help="Check retrieval database and backend health",
    )
    parser.add_argument("database")
    parser.add_argument("--test-vectors", action="store_true")
    parser.set_defaults(func=cmd_retrieval_status)

    parser = sub.add_parser(
        "analyze-code",
        help="Run the advanced Python dependency/complexity analyzer",
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.set_defaults(func=cmd_analyze_code)

    parser = sub.add_parser(
        "metrics",
        help="Collect project LOC and complexity metrics",
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.set_defaults(func=cmd_metrics)

    parser = sub.add_parser(
        "prioritize",
        help="Rank Python files by maintenance priority",
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.set_defaults(func=cmd_prioritize)

    parser = sub.add_parser(
        "optimize-context",
        help="Compress a text context extractively",
    )
    parser.add_argument("input")
    parser.add_argument("--max-chars", type=int, default=4000)
    parser.add_argument("--output", default="")
    parser.set_defaults(func=cmd_optimize_context)

    parser = sub.add_parser(
        "merge-state",
        help="Merge JSON state branches and report conflicts",
    )
    parser.add_argument("base")
    parser.add_argument("branches", nargs="+")
    parser.add_argument(
        "--strategy",
        choices=["latest", "preserve", "list"],
        default="latest",
    )
    parser.add_argument("--output", default="")
    parser.set_defaults(func=cmd_merge_state)

    parser = sub.add_parser(
        "guard-v2",
        help="Run structural and safety checks on a project",
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--required", default="")
    parser.add_argument("--max-file-bytes", type=int, default=5_000_000)
    parser.add_argument("--exclude-patterns", default="")
    parser.set_defaults(func=cmd_guard_v2)

    parser = sub.add_parser(
        "manifest",
        help="Create a SHA256 project file manifest",
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--output", default="")
    parser.set_defaults(func=cmd_manifest)

    parser = sub.add_parser(
        "changelog",
        help="Generate changelog from two file manifests",
    )
    parser.add_argument("old_manifest")
    parser.add_argument("new_manifest")
    parser.add_argument("--output", default="")
    parser.set_defaults(func=cmd_changelog)

    parser = sub.add_parser(
        "public-audit",
        help="Scan a public tree with an explicit denylist",
    )
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("denylist")
    parser.add_argument("--output", default="")
    parser.set_defaults(func=cmd_public_audit)

    parser = sub.add_parser(
        "toolkit-benchmark",
        help="Run a local retrieval/governance smoke benchmark",
    )
    parser.set_defaults(func=cmd_toolkit_benchmark)
