from __future__ import annotations

import argparse
import json
import os
import hashlib
from pathlib import Path
from typing import Any

from .workspace import (
    ProjectRegistry,
    ProjectWorkspace,
    WorkspaceError,
    benchmark_repeated_context,
)


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _workspace(args: argparse.Namespace) -> ProjectWorkspace:
    workspace = ProjectWorkspace(args.root, state_dir=args.state)
    workspace.initialize()
    return workspace


def command_project(args: argparse.Namespace) -> int:
    try:
        registry = ProjectRegistry(args.home)
        if args.project_command == "register":
            result = registry.register(args.root, name=args.name, aliases=args.alias, project_id=args.project_id)
        elif args.project_command == "use":
            result = dict(registry.resolve(args.reference) if args.session_id else registry.use(args.reference))
            if args.session_id:
                from .workspace import _write_json
                _write_json(Path(args.home)/"active_sessions"/(hashlib.sha256(args.session_id.encode()).hexdigest()+".json"), {"project_id":result["project_id"]})
                ws = ProjectWorkspace(result["root"])
                ws.initialize()
                result["context"] = ws.build_context(args.session_id)
        elif args.project_command == "resolve":
            ref=args.reference
            if args.session_id and not ref:
                pointer=Path(args.home)/"active_sessions"/(hashlib.sha256(args.session_id.encode()).hexdigest()+".json")
                ref=json.loads(pointer.read_text())["project_id"]
            result = registry.resolve(ref)
        else:
            result = registry.list_projects()
        _print({"status": "PASS", **result} if "status" not in result else result)
        return 0
    except (WorkspaceError, OSError, ValueError, json.JSONDecodeError) as exc:
        _print({"status": "ERROR", "error": str(exc)})
        return 1


def _load_json_argument(path: str | None, default: Any) -> Any:
    if not path:
        return default
    return json.loads(Path(path).read_text(encoding="utf-8"))


def command_workspace(args: argparse.Namespace) -> int:
    try:
        workspace = _workspace(args)
        command = args.workspace_command
        if command == "story":
            from .story import command as story_command
            result=story_command(workspace,args)
        elif command == "init":
            result = workspace.status()
            result["directory_policy"] = workspace.discover_layout()
            result["cards"] = workspace.render_cards()
        elif command == "status":
            result = workspace.status()
            result.update({
                "spec_count": len(workspace.list_specs()),
                "stale_verifications": workspace.stale_verifications(),
                "transactions": workspace._transaction_summaries(),
            })
        elif command == "cards":
            result = workspace.render_cards(force=args.force)
        elif command == "observe":
            result = workspace.observe_changes(actor=args.actor, reason=args.reason, task_id=args.task_id,
                                               spec_id=args.spec_id, requirement_ids=args.requirement)
        elif command == "spec-create":
            result = workspace.create_spec(args.spec_id, args.title, args.prompt, args.requirement, actor=args.actor)
        elif command == "spec-revise":
            requirements = args.requirement if args.requirement else None
            result = workspace.revise_spec(args.spec_id, title=args.title, requirements=requirements,
                                           actor=args.actor, reason=args.reason)
        elif command == "spec-accept":
            result = workspace.accept_spec(args.spec_id, actor=args.actor, reason=args.reason)
        elif command == "feature-set":
            result = workspace.set_feature(args.feature_id, title=args.title, status=args.status,
                                           requirement_ids=args.requirement, evidence=args.evidence,
                                           reason=args.reason, actor=args.actor)
        elif command == "who":
            from .focus import Focus
            result = Focus(workspace).who()
        elif command == "skill-link":
            from .focus import Focus
            result = Focus(workspace).link(args.file)
        elif command in {"focus", "note-add", "skill-bind", "skill-show"}:
            from .focus import Focus
            f = Focus(workspace)
            if command == "focus":
                result = f.select(args.task_id, args.step, session=args.session_id, paths=args.path)
            elif command == "note-add":
                result = f.note(args.id, args.text, task=args.task_id, step=args.step,
                                source=args.source, topic=args.topic, origin=args.origin, build=args.build, board=args.board, check_kind=args.check_kind, supersedes=args.supersedes)
            elif command == "skill-bind":
                result = f.bind(args.id, args.version, args.task_id, args.step, args.mode)
            else:
                result = f.show(args.id, args.version, args.spec_id)
        elif command == "skill-add":
            result = workspace.add_skill_profile(
                args.skill_id, version=args.version, scope=args.scope, provenance=args.provenance,
                compatibility=json.loads(args.compatibility), task_id=args.task_id,
                metadata=json.loads(args.metadata),
            )
        elif command == "artifact-add":
            result = workspace.register_artifact(
                args.artifact_id, args.path, kind=args.kind, status=args.status,
                provenance=json.loads(args.provenance), requirement_ids=args.requirement,
            )
        elif command == "issue-set":
            result = workspace.add_issue(args.issue_id, args.title, severity=args.severity,
                                         status=args.status, evidence=args.evidence)
        elif command == "recipe-add":
            result = workspace.add_recipe(args.recipe_id, command=args.recipe_command,
                                          inputs=args.input, outputs=args.output, description=args.description)
        elif command == "verification-graph":
            result = workspace.verification_graph()
        elif command == "verify-begin":
            environment = _load_json_argument(args.environment, {})
            result = workspace.begin_verification(args.recipe_id, environment=environment,
                                                  command=args.actual_command or None)
        elif command == "verify-record":
            environment = _load_json_argument(args.environment, {})
            result = workspace.record_verification(
                args.recipe_id, exit_code=args.exit_code, evidence=args.evidence,
                attempt_id=args.attempt_id, observation_kind=args.observation_kind,
                command=args.actual_command or None, environment=environment,
                reported_status=args.reported_status,
            )
        elif command in {"continue-intent", "continue-start", "continue-result", "continue",
                         "continuity-who", "continuity-intents"}:
            from .continuity import ContinuityLedger
            ledger = ContinuityLedger(workspace)
            if command == "continue-intent":
                expected = _load_json_argument(args.expected, {})
                if not isinstance(expected, dict):
                    raise WorkspaceError("expected_json_must_be_an_object")
                result = ledger.register_intent(
                    args.task_id, spec_id=args.spec_id, spec_revision=args.spec_revision,
                    owner=args.owner, operation_id=args.operation_id, targets=args.target,
                    evidence=args.evidence, expected_sha256=expected,
                    session_id=args.session_id, lease_seconds=args.lease_seconds,
                )
            elif command == "continue-start":
                result = ledger.mark_started(args.task_id, args.lease_token, executor_pid=args.executor_pid)
            elif command == "continue-result":
                environment = _load_json_argument(args.environment, {})
                result = ledger.record_result(
                    args.task_id, args.lease_token, exit_code=args.exit_code,
                    command=args.actual_command, environment=environment,
                    side_effect_count=args.side_effect_count,
                )
            elif command == "continue":
                alive = {"alive": True, "not-alive": False, "unknown": None}[args.executor_state]
                result = ledger.continue_task(args.task_id, session_id=args.session_id, executor_alive=alive)
            elif command == "continuity-who":
                result = ledger.who()
            else:
                result = {"status": "PASS", "intents": ledger.intents(args.task_id)}
        elif command == "context":
            result = workspace.build_context(args.session_id, budget_tokens=args.budget_tokens, page=args.page)
        elif command == "propose":
            changes = _load_json_argument(args.changes, {})
            if not isinstance(changes, dict):
                raise WorkspaceError("changes_json_must_be_an_object")
            result = workspace.propose_changes(changes, actor=args.actor, task_id=args.task_id,
                                               spec_id=args.spec_id, requirement_ids=args.requirement,
                                               reason=args.reason, authorized_scopes=args.scope, dependencies=args.dependency)
        elif command == "validate":
            checks = _load_json_argument(args.checks, [])
            if not isinstance(checks, list):
                raise WorkspaceError("checks_json_must_be_an_array")
            result = workspace.validate_transaction(args.transaction_id, checks=checks, validator=args.validator)
        elif command == "commit":
            result = workspace.commit_transaction(args.transaction_id)
        elif command == "recover":
            result = workspace.recover_transaction(args.transaction_id)
        elif command == "benchmark":
            tasks = args.task or ["resume the current task", "verify the last change", "prepare the next exact action"]
            result = benchmark_repeated_context(workspace, tasks, budget_tokens=args.budget_tokens)
            if args.output:
                output = Path(args.output)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                result["output"] = str(output)
        else:
            raise WorkspaceError(f"unknown_workspace_command:{command}")
        _print({"status": "PASS", **result} if "status" not in result else result)
        return 0 if result.get("status") not in {"ERROR", "FAIL", "INCOMPLETE"} else 1
    except (WorkspaceError, OSError, ValueError, json.JSONDecodeError) as exc:
        _print({"status": "ERROR", "error": str(exc)})
        return 1


def add_workspace_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    default_home = os.environ.get("LACA_HOME", str(Path.home() / ".laca"))
    project = sub.add_parser("project", help="Register, resolve, and switch among isolated projects")
    project.add_argument("--home", default=default_home, help="Global registry directory (or LACA_HOME)")
    project_sub = project.add_subparsers(dest="project_command", required=True)
    register = project_sub.add_parser("register", help="Register a project and create its passport")
    register.add_argument("root")
    register.add_argument("--name", default=None)
    register.add_argument("--alias", action="append", default=[])
    register.add_argument("--project-id", default=None)
    use = project_sub.add_parser("use", help="Select the active project by ID, name, alias, or path")
    use.add_argument("reference")
    use.add_argument("--session-id", help="Restore the selected project focus into this chat session")
    resolve = project_sub.add_parser("resolve", help="Resolve one unambiguous project reference")
    resolve.add_argument("--session-id")
    resolve.add_argument("reference", nargs="?", default=None)
    project_sub.add_parser("list", help="List project passports without loading project content")
    for parser in project_sub.choices.values():
        parser.set_defaults(func=command_project)

    workspace = sub.add_parser("workspace", help="Manage specifications, continuity, context, and safe transactions")
    workspace.add_argument("--root", default=".", help="Project root")
    workspace.add_argument("--state", default=None, help="Workspace state directory; default ROOT/AI_STATE/workspace")
    workspace_sub = workspace.add_subparsers(dest="workspace_command", required=True)

    from .story import parsers as story_parsers
    story_parsers(workspace_sub)
    workspace_sub.add_parser("init", help="Initialize project workspace and continuation cards")
    workspace_sub.add_parser("status", help="Show compact workspace status")
    cards = workspace_sub.add_parser("cards", help="Regenerate START_HERE.md and NEXT.md")
    cards.add_argument("--force", action="store_true", help="Replace manually edited cards explicitly")
    observe = workspace_sub.add_parser("observe", help="Record external host-file changes")
    observe.add_argument("--actor", default="UNKNOWN")
    observe.add_argument("--reason", default=None)
    observe.add_argument("--task-id", default=None)
    observe.add_argument("--spec-id", default=None)
    observe.add_argument("--requirement", action="append", default=[])

    spec_create = workspace_sub.add_parser("spec-create", help="Create immutable specification revision 1")
    spec_create.add_argument("spec_id")
    spec_create.add_argument("--title", required=True)
    spec_create.add_argument("--prompt", required=True)
    spec_create.add_argument("--requirement", action="append", required=True)
    spec_create.add_argument("--actor", default="UNKNOWN")
    spec_revise = workspace_sub.add_parser("spec-revise", help="Append a specification revision")
    spec_revise.add_argument("spec_id")
    spec_revise.add_argument("--title", default=None)
    spec_revise.add_argument("--requirement", action="append", default=[])
    spec_revise.add_argument("--actor", default="UNKNOWN")
    spec_revise.add_argument("--reason", required=True)
    spec_accept = workspace_sub.add_parser("spec-accept", help="Accept the current immutable revision")
    spec_accept.add_argument("spec_id")
    spec_accept.add_argument("--actor", default="UNKNOWN")
    spec_accept.add_argument("--reason", default="accepted")

    feature = workspace_sub.add_parser("feature-set", help="Create or update a persistent feature record")
    feature.add_argument("feature_id")
    feature.add_argument("--title", required=True)
    feature.add_argument("--status", required=True)
    feature.add_argument("--requirement", action="append", default=[])
    feature.add_argument("--evidence", action="append", default=[])
    feature.add_argument("--reason", default="")
    feature.add_argument("--actor", default="UNKNOWN")
    skill = workspace_sub.add_parser("skill-add", help="Append an immutable procedure profile")
    skill.add_argument("skill_id")
    skill.add_argument("--version", required=True)
    skill.add_argument("--scope", choices=("global", "project", "task"), required=True)
    skill.add_argument("--provenance", required=True)
    skill.add_argument("--task-id", default=None)
    skill.add_argument("--compatibility", default="{}", help="JSON object")
    skill.add_argument("--metadata", default="{}", help="JSON object; authority fields are rejected")
    workspace_sub.add_parser("skill-link").add_argument("file")
    workspace_sub.add_parser("who")
    for name in ("focus", "note-add", "skill-bind", "skill-show"):
        cmd = workspace_sub.add_parser(name)
        if name != "focus":
            cmd.add_argument("id")
        if name != "skill-show":
            cmd.add_argument("--task-id", required=name == "skill-bind")
            cmd.add_argument("--step")
        if name.startswith("skill-"):
            cmd.add_argument("--version", required=True)
        if name == "focus":
            cmd.add_argument("--session-id", required=True)
            cmd.add_argument("--path", action="append", default=[])
        if name == "skill-show": cmd.add_argument("--spec-id")
        if name == "skill-bind":
            cmd.add_argument("--mode", choices=["only","recommend"], default="recommend")
        if name == "note-add":
            for flag in ("--build","--board","--check-kind","--supersedes"): cmd.add_argument(flag)
            cmd.add_argument("--text", required=True)
            cmd.add_argument("--source")
            cmd.add_argument("--origin", default="unspecified")
            cmd.add_argument("--topic")
    artifact = workspace_sub.add_parser("artifact-add", help="Register one output and its provenance")
    artifact.add_argument("artifact_id")
    artifact.add_argument("path")
    artifact.add_argument("--kind", required=True)
    artifact.add_argument("--status", required=True)
    artifact.add_argument("--provenance", default="{}", help="JSON object")
    artifact.add_argument("--requirement", action="append", default=[])
    issue = workspace_sub.add_parser("issue-set", help="Create or update a project issue")
    issue.add_argument("issue_id")
    issue.add_argument("--title", required=True)
    issue.add_argument("--severity", choices=("low", "medium", "high", "critical"), default="medium")
    issue.add_argument("--status", default="OPEN")
    issue.add_argument("--evidence", action="append", default=[])

    recipe = workspace_sub.add_parser("recipe-add", help="Record a reproducible build or test recipe")
    recipe.add_argument("recipe_id")
    recipe.add_argument("--command", dest="recipe_command", nargs="+", required=True)
    recipe.add_argument("--input", action="append", default=[])
    recipe.add_argument("--output", action="append", default=[])
    recipe.add_argument("--description", default="")
    workspace_sub.add_parser("verification-graph", help="Show declared file producer/consumer dependencies")
    verify_begin = workspace_sub.add_parser("verify-begin", help="Snapshot declared files before observed execution")
    verify_begin.add_argument("recipe_id")
    verify_begin.add_argument("--environment", default=None, help="Optional JSON object file")
    verify_begin.add_argument("--actual-command", action="append", default=[])
    verify = workspace_sub.add_parser("verify-record", help="Record observed execution or a clearly labelled reported result")
    verify.add_argument("recipe_id")
    verify.add_argument("--exit-code", type=int, required=True)
    verify.add_argument("--evidence", action="append", default=[])
    verify.add_argument("--attempt-id", default=None)
    verify.add_argument("--observation-kind", choices=("OBSERVED_EXECUTION", "REPORTED_RESULT"), default="OBSERVED_EXECUTION")
    verify.add_argument("--reported-status", default=None)
    verify.add_argument("--environment", default=None, help="Optional JSON object file")
    verify.add_argument("--actual-command", action="append", default=[])

    intent = workspace_sub.add_parser("continue-intent", help="Atomically register one task/spec/operation intent")
    intent.add_argument("--task-id", required=True)
    intent.add_argument("--spec-id", required=True)
    intent.add_argument("--spec-revision", type=int, required=True)
    intent.add_argument("--owner", required=True)
    intent.add_argument("--operation-id", default=None)
    intent.add_argument("--target", action="append", default=[])
    intent.add_argument("--evidence", action="append", default=[])
    intent.add_argument("--expected", default=None, help="JSON object: relative path -> expected SHA-256 or null")
    intent.add_argument("--session-id", default=None, help="Visibility metadata only; never a credential")
    intent.add_argument("--lease-seconds", type=int, default=300)
    start = workspace_sub.add_parser("continue-start", help="Record one executor start using its lease capability")
    start.add_argument("--task-id", required=True)
    start.add_argument("--lease-token", required=True)
    start.add_argument("--executor-pid", type=int, default=None)
    result_parser = workspace_sub.add_parser("continue-result", help="Record observed executor result exactly once")
    result_parser.add_argument("--task-id", required=True)
    result_parser.add_argument("--lease-token", required=True)
    result_parser.add_argument("--exit-code", type=int, required=True)
    result_parser.add_argument("--actual-command", action="append", default=[])
    result_parser.add_argument("--environment", default=None, help="Optional JSON object file")
    result_parser.add_argument("--side-effect-count", type=int, default=1)
    continue_parser = workspace_sub.add_parser("continue", help="Reconcile task, operation, session, files, and evidence without rerun")
    continue_parser.add_argument("--task-id", required=True)
    continue_parser.add_argument("--session-id", default=None)
    continue_parser.add_argument("--executor-state", choices=("alive", "not-alive", "unknown"), default="unknown")
    workspace_sub.add_parser("continuity-who", help="Show owners, leases, task/operation state, and session visibility metadata")
    intents = workspace_sub.add_parser("continuity-intents", help="Show preserved accepted and refused intents")
    intents.add_argument("--task-id", default=None)
    context = workspace_sub.add_parser("context", help="Build a paged, session-aware continuation packet")
    context.add_argument("--session-id", required=True)
    context.add_argument("--budget-tokens", type=int, default=1200)
    context.add_argument("--page", type=int, default=0)

    propose = workspace_sub.add_parser("propose", help="Create a no-write proposal from a JSON path/content map")
    propose.add_argument("--dependency", action="append", default=[])
    propose.add_argument("--changes", required=True, help="JSON file: relative path -> UTF-8 text or null for delete")
    propose.add_argument("--actor", default="UNKNOWN")
    propose.add_argument("--task-id", default=None)
    propose.add_argument("--spec-id", default=None)
    propose.add_argument("--requirement", action="append", default=[])
    propose.add_argument("--reason", default="")
    propose.add_argument("--scope", action="append", default=[])
    validate = workspace_sub.add_parser("validate", help="Recheck base hashes and attach validation checks")
    validate.add_argument("transaction_id")
    validate.add_argument("--checks", default=None, help="Optional JSON array of check results")
    validate.add_argument("--validator", default="UNKNOWN")
    commit = workspace_sub.add_parser("commit", help="Commit a validated proposal with a recovery journal")
    commit.add_argument("transaction_id")
    recover = workspace_sub.add_parser("recover", help="Roll a partial journaled commit forward")
    recover.add_argument("transaction_id")
    benchmark = workspace_sub.add_parser("benchmark", help="Compare repeated baseline and resume context sizes")
    benchmark.add_argument("--task", action="append", default=[])
    benchmark.add_argument("--budget-tokens", type=int, default=1200)
    benchmark.add_argument("--output", default=None)

    for parser in workspace_sub.choices.values():
        parser.set_defaults(func=command_workspace)
