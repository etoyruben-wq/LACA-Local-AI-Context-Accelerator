# LACA 1.0 development — Local Agent Context Adapter

**Version:** 1.0.0.dev5 development candidate (based on the unchanged dev4 handoff)  
**Author:** Ruben Galstyn / Galstyn Ruben Smbatovych

LACA is an agent-independent, local-first project memory and evidence toolkit for AI coding agents.

Dev5 adds declared-output fingerprints, a file→producer→consumer verification graph, cycle-safe selective reverify with causal chains, and explicit separation between reported results and observed executions. It also adds a durable task/operation continuation ledger: task state, operation state and session visibility remain separate; owner/spec revision/lease races are serialized across processes; repeated `continue` cannot create a second execution record. Commit recovery now validates a hash-bound journal before replay and preserves corrupt journals for forensics. See [`AI/RECOVERY_DEV5_UA.md`](AI/RECOVERY_DEV5_UA.md).

The dev.1 workspace layer adds an isolated registry for many projects, stable project passports, immutable specification revisions, feature/skill/artifact continuity, generated `START_HERE.md` and `NEXT.md` cards, project/session context delivery tracking, dependency-aware stale verification, and journaled `propose → validate → commit` with stale-base rejection and crash recovery. Start with `py AI\run.py workspace init`; see [`AI/WORKSPACE_1_0.md`](AI/WORKSPACE_1_0.md), [`AI/VALIDATE_COMMIT.md`](AI/VALIDATE_COMMIT.md), and the [workspace demo](examples/workspace_demo/README.md).

This remains a development candidate, not a final 1.0 release. The included reference-token benchmark is reproducible but is not a provider/model billing-token claim.

The 1.0 development build adds verifiable knowledge checkpoints, stable file anchors, change deltas, budgeted agent resume, a read-only V-PACK state projection, exact on-demand Ghost records, environment/tool provenance, and a hash-chained Scar ledger for negative experience. Recent audit hardening adds an operator-pinned Policy Root, per-agent credentials, self-approval rejection, authenticated task creation, expiring leases without caller-controlled time, automatic Scar checks during `state verify`, and bounded Ghost paging. See [`AI/KNOWLEDGE_STATE.md`](AI/KNOWLEDGE_STATE.md) for setup, commands, integration boundaries, and current limits.

LACA 1.0-dev exposes the complete file map from the latest checkpoint plus indexed changes observed by full checkpoints and metadata-triggered fast scans in 24-hour, weekly, monthly, and yearly windows. Resume no longer hashes the full tree; `continue` reuses unchanged file hashes and records detected changes. A full-hash reconciliation runs at most weekly, and `state deep-scan` remains available on demand. Fast scans can miss edits that preserve both file size and modification time, so use deep-scan when integrity must be confirmed. See [`AI/EVENT_MAPS.md`](AI/EVENT_MAPS.md) for the boundaries.

It gives agents a persistent project map, task file, code graph, action points, result history, Agent Trace Stamp, mistake memory, Skill Protocol, local evidence retrieval, retrieval governance, project analysis, task prioritization, context optimization, state merging, release guards, and changelog generation.

This public release remains neutral and standalone. It does not include private project-specific architecture, private hardware logic, private datasets, private accelerators, or private project rules.

## What LACA v0.9.0 adds

- Local SQLite evidence store.
- Exact ID and exact phrase lookup.
- SQLite FTS5 lexical retrieval with bounded fallback.
- Optional local embedding backend protocol.
- Deterministic vector plumbing backend, explicitly not a semantic model.
- Eligible-only reciprocal-rank fusion.
- Cross-channel duplicate amplification guard.
- Freshness and lifecycle filtering.
- Deduplication governance.
- Conservative contradiction detection.
- Explicit abstention when evidence is stale, contradictory, unavailable, or insufficient.
- Generic typed evidence graph.
- Retrieval health status.
- Advanced Python code analyzer.
- Project metrics collector.
- Smart task prioritizer.
- Extractive context optimizer.
- JSON state merger with conflict reports.
- Project Guard v2.
- SHA256 manifests and changelog generation.
- Public-tree denylist audit.

## Existing project-memory features

- Persistent project map in `AI_STATE/project_map.json`.
- User task file from `AI/TASK.md` or `AI/ТЗ_UA.md`.
- Compact context in `AI_OUT/context_state.vmem`.
- Action points in `AI_OUT/action_points.tsv`.
- Code graph for functions, classes, methods, imports, calls, and inheritance.
- Agent Trace Stamp and mistake memory.
- Skill Protocol for generic agents, Codex, Antigravity, and Cursor.
- Host Project Scope Guard.
- Empty-task detection and explicit task-source priority.

## Quick start

Copy the `AI` folder into the root of a project:

```text
MyProject/
  AI/
  src/
  README.md
```

First run:

```bat
py AI\run.py scan
```

Continue:

```bat
py AI\run.py continue
```

Code graph:

```bat
py AI\run.py graph
```

Status:

```bat
py AI\run.py status
```

Workspace continuation:

```bat
py AI\run.py workspace init
py AI\run.py workspace status
py AI\run.py workspace context --session-id agent-1 --budget-tokens 1200
```

## Local evidence retrieval

Create the local database:

```bat
py AI\run.py retrieval-init AI_STATE\evidence.db
```

Add records from JSON:

```bat
py AI\run.py retrieval-add AI_STATE\evidence.db records.json
```

Search:

```bat
py AI\run.py retrieval-search AI_STATE\evidence.db "bounded parser"
```

The optional deterministic vector backend validates plumbing only:

```bat
py AI\run.py retrieval-add AI_STATE\evidence.db records.json --test-vectors
py AI\run.py retrieval-search AI_STATE\evidence.db "bounded parser" --test-vectors
```

It is not a semantic embedding model and must not be presented as one.

## Project tools

```bat
py AI\run.py analyze-code .
py AI\run.py metrics .
py AI\run.py prioritize .
py AI\run.py optimize-context notes.txt --max-chars 4000
py AI\run.py merge-state base.json branch_a.json branch_b.json
py AI\run.py guard-v2 .
py AI\run.py manifest . --output AI_OUT\manifest.json
py AI\run.py changelog old_manifest.json new_manifest.json
py AI\run.py toolkit-benchmark
```

## Main generated outputs

```text
AI_OUT/context_state.vmem
AI_OUT/action_points.tsv
AI_OUT/context_report.md
AI_OUT/current_task.md
AI_OUT/code_graph.json
AI_OUT/graph_report.md
AI_OUT/graph.html
AI_OUT/last_transformer_stamp.md
AI_OUT/mistake_report.md
AI_OUT/skill_protocol_context.md
```

Persistent state:

```text
AI_STATE/project_map.json
AI_STATE/change_log.jsonl
AI_STATE/result_history.jsonl
AI_STATE/agent_trace.jsonl
AI_STATE/mistake_memory.jsonl
AI_STATE/evidence.db
```

## Governance principles

```text
retrieved != eligible != trusted
```

- Eligibility is checked before fusion.
- Duplicate retrieval paths do not create independent evidence.
- Stale, expired, deleted, and superseded records are excluded.
- Unresolved contradictions remain visible.
- LACA abstains when no eligible evidence remains.
- Vector and reranker backends are optional.
- Network access, telemetry, model downloads, and reranking are not automatic.

## Public scope

This release intentionally excludes private project-specific architecture, private binary memory formats, private formulas, private source paths, private hashes, private datasets, and hardware integration.

## License

Licensed under the PolyForm Noncommercial License 1.0.0. Commercial use requires separate written permission from the author.

## Development 1.0.0.dev2
Project, task and step notes; scoped skill selection and shared skill references. [Usage](docs/FOCUS_UA.md).

## 1.0.0.dev3
Per-chat focus, activity roster, dependency checks, scoped note replacement and advisory skill actions. See docs/FOCUS_UA.md in the package.

## 1.0.0.dev4 — Story continuity
Timed shot cards, reference images, editorial review queue and optional ffprobe duration checks. See docs/STORY_UA.md.
