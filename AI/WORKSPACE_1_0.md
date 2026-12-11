# LACA 1.0 Workspace Layer

Status: development candidate (`1.0.0.dev1`), not a final 1.0 release.

The workspace layer adds durable multi-project routing and continuation records without changing the 0.9 retrieval, evidence, graph, Ghost, Scar, environment, event-map, or coordination formats.

## Quick start

From a project that contains the drop-in `AI` folder:

```powershell
py AI\run.py workspace init
py AI\run.py workspace spec-create core --title "Canonical requirements" --prompt "Original request" --requirement "REQ-001 text"
py AI\run.py workspace spec-accept core --actor reviewer
py AI\run.py workspace feature-set F-001 --title "First feature" --status IMPLEMENTED --requirement REQ-001
py AI\run.py workspace cards
py AI\run.py workspace context --session-id agent-1 --budget-tokens 1200
```

The installed `laca` entry point exposes the same commands and lets callers set `--root` and `--state` explicitly.

## Project registry and isolation

The global registry contains passports and routing data only. Project knowledge stays under each project's `AI_STATE/workspace`.

```powershell
laca project --home D:\laca-registry register D:\projects\alpha --name Alpha --alias a
laca project --home D:\laca-registry use a
laca project --home D:\laca-registry list
```

Project resolution accepts an exact ID, name, alias, or canonical path. Ambiguous aliases fail with the matching project IDs instead of guessing. A stable project ID is stored in `passport.json` and reused on restart. Tests register and resolve 20 projects with distinct state roots.

## Persistent project records

- `specs/<id>/rev-NNNN.json`: immutable requirement/specification revisions.
- `specs/<id>/acceptance-rev-NNNN.json`: explicit acceptance marker; old revisions are not rewritten.
- `features.json` and generated `FEATURE_STATUS.md`: feature continuity with explicit lifecycle status and evidence.
- `skills.json` and generated `SKILL_CATALOG.md`: versioned global/project/task procedure profiles. Authority/permission fields are rejected; a skill never grants authority.
- `directory_policy.json`: records existing conventional directories without moving or renaming them.
- `artifacts.json`: output path, hash, lifecycle state, requirement links, and provenance.
- `changes.jsonl` and generated `CHANGES.md`: observed add/modify/delete/confirmed-rename events. Unauthenticated external edits use actor `UNKNOWN`.
- `issues.json`: open issues/blockers and evidence.
- `verification_map.json`: reproducible recipes, input hashes, results, and stale-result detection.
- `sessions.json`: project/session/state-version context deliveries and content IDs.
- `transactions/<id>`: proposal, validation, staging, backups, and recovery journal.

Generated root cards are deliberately small:

- `START_HERE.md` answers which project/spec/build/evidence is current.
- `NEXT.md` lists unfinished features, issues, stale verification, and interrupted transactions.

If a human edits a generated card, LACA leaves it intact and writes a candidate under `AI_STATE/workspace/*.generated`. Replacement requires `workspace cards --force`.

## Context budgeting

Context items have stable content IDs and deterministic size estimates. Accepted specifications, high/critical blockers, stale verification, recovery state, and the project passport are mandatory. If they exceed the budget, LACA pages them and returns `PARTIAL_MANDATORY` plus every omitted ID; it never silently discards mandatory content. Optional content already delivered to the same project session is referenced rather than resent.

The estimate is a conservative UTF-8 byte proxy, not provider billing. See `TOKEN_BENCHMARK.md` for the separate reproducible reference-token benchmark.

## Directory and artifact policy

LACA detects existing `src`, `docs`, `tests`, `reports`, `releases`, `firmware`, `tmp`, and `archive` directories case-insensitively. It records them and preserves the host layout. It does not move files merely to make the layout conventional. Artifact lifecycle states are `CREATED`, `VERIFIED`, `ACCEPTED`, `INSTALLED`, `STALE`, `REJECTED`.

## Compatibility

All existing 0.9 and earlier 1.0-development commands remain valid. Workspace state uses a new directory and does not migrate or rewrite existing knowledge checkpoints, event maps, Ghost blobs, Scar ledgers, environment records, or coordination policy roots.

