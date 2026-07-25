# LACA Changelog

## v0.9.0

- Added retrieval and evidence governance.
- Added typed evidence graph.
- Added project analysis, metrics, prioritization, context optimization, state merging, Project Guard v2, manifests, and changelog generation.
- Corrected Ukrainian task/manual filenames.
- Added tests and public leakage audit.

# Changelog

## v0.8.9 — Task File Priority Fix

Fixed a real bug in task-file selection.

`AI/ТЗ_UA.md` ships as a template and is always non-empty (it contains
placeholder instructions). The previous candidate order
(`ТЗ_UA.md` → `TASK.md` → `TASK.txt`) picked the *first existing non-empty*
file, so a real task written into `AI/TASK.md` was silently ignored whenever
the untouched `AI/ТЗ_UA.md` template was still present alongside it. The
empty-task guard would then (correctly, but for the wrong file) report the
task as template-only, even though the user had written a real task in a
different candidate file.

Changed:

- `read_task_document()` now inspects every candidate file and selects the
  first one containing real (non-template) content, regardless of its
  position in the candidate list.
- Falls back to the first non-empty candidate only if none contain real
  content (preserves the existing empty/template-task guard behavior).
- Falls back to the generic default task only if no candidate file exists.
- Introduced a shared `is_template_only_text()` / `BOILERPLATE_MARKERS`
  helper so template detection is consistent between task-file selection
  and task summarization.

## v0.8.8 — Public Host Project Scope Guard

Prepared LACA for GitHub publication without the deferred multi-agent coordinator.

Added root-level GitHub files:

- `README.md`
- `INSTALL.md`
- `AGENTS.md`
- `LICENSE`
- `.gitignore`
- `RELEASE_NOTES_v0.8.8.md`
- `docs/GITHUB_DESCRIPTION.md`

Public scope clarified:

- no multi-agent parallel coordinator in this release;
- no private vector architecture guard;
- no private accelerators;
- no Android companion module;
- agent-independent project memory and Skill Protocol remain included.

## v0.8.8 — Public Skill Protocol

Added:

- public LACA Skill Protocol;
- `AI/SKILL_PROTOCOL.md`;
- `AI/SKILL_PROTOCOL_UA.md`;
- `AI/AGENT_BOOTSTRAP.md`;
- `AI/AGENT_BOOTSTRAP_UA.md`;
- generic agent skill file;
- Codex-style agent instructions;
- Antigravity skill file;
- Cursor rules file;
- `py AI\run.py skill` command;
- `AI_OUT/skill_protocol_context.md`;
- compact skill-protocol injection into `context_state.vmem` and `context_report.md`.

Purpose:

```text
LACA is an agent-independent project memory and workflow protocol.
```

## v0.8.4 — Public Agent Trace Stamp

Added:

- Agent Trace Stamp layer;
- mistake memory;
- previous-action ledger;
- `AI_STATE/agent_trace.jsonl`;
- `AI_STATE/transformer_stamp.jsonl`;
- `AI_STATE/mistake_memory.jsonl`;
- `AI_OUT/last_transformer_stamp.md`;
- `AI_OUT/agent_trace_report.md`;
- `AI_OUT/mistake_report.md`;
- `AI/AGENT_TRACE_STAMP.md`;
- `AI/RUN_TRACE.bat`;
- `py AI\run.py trace` command.

Changed:

- `py AI\run.py result` now records a stamp after saving result/change history.
- `scan`, `continue`, and `graph` inject recent stamp/mistake memory into `context_state.vmem`.
- README and manuals now describe the agent action ledger.

Core positioning:

```text
Graph tools map the codebase.
LACA maps the codebase, the task, and the agent's previous actions.
```

## v0.8.3 — Public Full Code Map

Added Python AST graph, query/path/explain, graph.html, incremental graph cache, optional Tree-sitter hooks, and compiler/syntax probes.

## v0.8.2 — Public Code Graph + Attention

Added code graph layer and transformer attention guide.

## v0.8.1 — Public BM25F + Cyrillic

Added BM25F-style field ranking and Unicode/Cyrillic tokenizer.

## v0.8 — Minimal User Manual

Added minimal user manual and simplified first-run/continue workflow.
