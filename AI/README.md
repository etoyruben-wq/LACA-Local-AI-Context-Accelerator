# LACA Local Agent Context Adapter v1.0.0.dev1 development candidate

Normal startup refreshes a compact host/toolchain profile. To record an
explicit build or script command, use `python AI/run.py env run --tool <tool>
--input <file> --output <file> -- <command>`. Only wrapped commands and
caller-declared files are attributed; see `KNOWLEDGE_STATE.md` for details.

**Version:** 1.0.0.dev5 development candidate based on the unchanged dev4 handoff  
**Author:** Ruben Galstyn / Galstyn Ruben Smbatovych

LACA is an agent-independent, local-first project memory and evidence toolkit for AI coding agents.

The additive workspace layer provides project passports, immutable spec revisions, persistent feature/skill/artifact registries, continuation cards, context-delivery accounting, stale verification, and journaled validated commits. Run `py AI\run.py workspace init` and read [`WORKSPACE_1_0.md`](WORKSPACE_1_0.md). This is not a final 1.0 release.

The 1.0 development build adds local knowledge-state checkpoints, compact no-full-hash resume, paged full-checkpoint file-map queries, indexed daily/weekly/monthly/yearly views of changes observed by fast scans and checkpoints, and an explicit deep-scan command. Routine `continue` reuses unchanged hashes and records metadata-triggered changes; a full-hash reconciliation is scheduled weekly. Same-size/same-mtime edits can wait until deep scan to be detected. LACA's unmeasured benchmark target is at least 35% average total-token savings on resumed tasks with correctness preserved. See [`KNOWLEDGE_STATE.md`](KNOWLEDGE_STATE.md) and [`EVENT_MAPS.md`](EVENT_MAPS.md) for limits and measurement rules.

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
