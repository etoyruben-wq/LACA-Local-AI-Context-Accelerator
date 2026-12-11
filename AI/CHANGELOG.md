# LACA Changelog

## 1.0.0.dev10 — Dynamic Perimeter: Context TTL, Strict State Guard, Real Chat Vectors, LF Parity, Micro-Skill TTL

- **P0-1 (`STALE_CONTEXT`):** Added `expires_at_ms` (default 60s, override via `contract.context_ttl_ms`) to `ssd-context-v1`; all agent commands (`start`, `signal-done`, `abort`, `apply-patch`) enforce freshness (`exit 13` on stale/missing context).
- **P0-2 (`INVALID_STATE`):** `ssd signal-done` rejects non-`EXECUTING` contracts (such as already `REVERTED`/`BLOCKED` contracts) with `INVALID_STATE` (`exit 13`), while keeping `ssd abort` open as an escape hatch in `LOCKED`, `EXECUTING`, `HALT`, `SIGNALED`, and `REVERTING`.
- **P1-1 (Real E2E Chat Vectors):** Hardened `scripts/apply_patch.py` and added `ssd apply-patch` + `test-vectors/` (`deepseek-web-real-1.txt`, `kimi-chat-real-1.txt`, `windows-paths-1.txt`, `malformed-1.txt`) supporting Markdown fence stripping, Windows `\` diff header normalization, whitespace around `contract =`, and deterministic `PATCH_PARSE_ERROR` (`exit 2`).
- **P1-2 (Cross-Platform LF Parity):** `_canonical_context_bytes` writes ASCII-safe sorted LF bytes via binary `wb` and normalizes `CRLF -> LF` before `context_state_sha256` verification.
- **P2-2 (Micro-Skills TTL / `STALE`):** Added idempotent `ttl_days` (default 30) and `activated_at_ms` migration to `economizer.sqlite::micro_skills`, automatic `STALE` filtering from context, `economizer skills --all` `stale_skills` block, and 3-session reactivation.
- Documented in `AI/THREAT_MODEL.md` that Linux `bwrap` provides read-only filesystem isolation without account isolation (`P2-1` deferred to `dev11`).

## 1.0.0.dev9 — Zero-SQLite Agent Boundary, Hardened Win11/Linux ACLs, and Chat Patch Applier

- Eliminated direct SQLite access from all agent-facing SSD commands (`ssd context`, `ssd start`, `ssd signal-done`, `ssd abort`): Verifier atomically exports hash-verified `AI_OUT/context_state.json` (`ssd-context-v1`), while agents communicate solely via `START.json`, `DONE.json`, `ABORT.json`, and `agent_reasoning.log` in `staging/contract-<id>/`.
- Hardened `scripts/setup_acl.ps1` following Red-Team audit: `AI_STATE/` and `backups/` set to `NOACCESS` (blocking direct SQLite `UPDATE` and `-wal`/`-shm` poisoning), non-propagating `ROOT_RO` on project root, `RO` on `AI_OUT/` and `scripts/`, and container-protected `staging/` with per-contract `RW_FILES_ONLY`.
- Added Linux physical enforcement counterpart `scripts/run_bwrap_agent.sh` (`bwrap` read-only root + `--perms 0000 --tmpfs` over `AI_STATE` and `backups` + RW bind on `staging/contract-<id>`).
- Added zero-float, zero-slash-literal, zero-dependency `scripts/apply_patch.py` for structured chat-mode patches (`<<<LACA_PATCH_BEGIN>>>` / `<<<LACA_NOTES_BEGIN>>>`) and `docs/AGENT_ADAPTER_SPEC.md`.

## 1.0.0.dev8 — SSD Enforcement Layer (Execution Contracts, Isolated Overlay Verifier, Admin Lock, Auto-Revert, Win11 ACL)

- Added `laca.ssd` (`SSDController`, dependency-free YAML-subset/JSON `ssd-contract-v1` parser & validator, isolated overlay `verify()`, and hash-verified `revert()`).
- Reused existing SQLite databases without database sprawl: `ssd_contracts`, `ssd_gates`, `ssd_verifier_runs`, `ssd_admin_audit` in `coordination.sqlite`; `ssd_reverts` in `continuity.sqlite`; `ssd_acceptance_loop` in `economizer.sqlite`.
- Locked `economizer loop-reset`, `skill-set`, and `tools-restore` behind `@require_admin_token` (`LACA_COORD_ADMIN_TOKEN` verified against `~/.config/laca/coord_admin_token.sha256`, exit code 13 on unauthorized call, audited in `ssd_admin_audit`).
- Extended Loop Guard with `ssd_acceptance_loop` keyed by `(contract_id, acceptance_idx)` so compiler/test flag tweaks cannot reset semantic failure streaks (`streak=2 -> REDIRECT`, `streak>=3 -> HALT + forced revert_and_block`).
- Added Windows 11 NTFS physical enforcement scripts (`scripts/setup_acl.ps1`, `scripts/run_as_laca_agent.bat`), `examples/ssd/contract.minimal.yaml`, `docs/SSD_SPEC_UA.md`, and `CONTRACT_STATE` export in `build_vpack_projection`.

## 1.0.0.dev7 — deterministic 0-float TokenEconomizer (Micro-Skills, Tool Bitmask, SHA-256 Loop Guard)

- Added `laca.economizer.TokenEconomizer` (`AI_STATE/economizer.sqlite`), a zero-float, zero-LLM cost and loop controller using pure integer counters, bitmasks, and SHA-256 signatures.
- Micro-Skills Ledger: records `FAIL -> OK` command recoveries across distinct sessions, promotes rules to `ACTIVE` at `k = 3` sessions, and degrades `ACTIVE -> WEAKENED -> QUARANTINED` on subsequent canonical failures without deleting history.
- Tool Bitmask & Idle Pruning: assigns deterministic bit slots (`1 << slot`) per tool category, filters non-profile categories (`c11_build`, `rtl_fpga`, `python_test`, `docs_audit`, `full`) on turn 0, and prunes unpinned tools after 10 idle prompts across 2+ sessions or 5 consecutive unused sessions (`tools-restore` re-enables).
- SHA-256 Loop Guard: strips volatile runtime tokens (timestamps, PIDs, hex addresses) from `stderr` and tracks consecutive identical error signatures (`1 -> ALLOW`, `2 -> REDIRECT`, `3+ -> HALT`), integrated with `env run --guard-loops`, `workspace context`, `knowledge_state.restore_context`, and `build_vpack_projection`.
- Fixed Python 3.10 compatibility in `environment._declared_project_constraints` when `tomllib` (Python 3.11+) is absent.

## v1.0.0.dev5 — canonical continue and verified declared outputs

- Records declared output state before and after execution and keeps legacy/report-only evidence `UNKNOWN`.
- Builds an explicit producer/consumer graph and propagates reverify only over declared, cycle-safe edges with causal reasons.
- Separates finished tasks, active operations, effect knowledge, and session visibility in a process-safe continuity ledger.
- Validates journal integrity before roll-forward and preserves corrupt material without authorizing target writes.
- Adds Windows process-race, kill-point, idempotence, corrupt-journal, controlled-write-error, Unicode/space path, and migration coverage.

## v1.0.0.dev1 — multi-project workspace and safe continuation

- Added a global passport registry with exact/ambiguous project resolution while keeping all knowledge state project-local.
- Added immutable specification revisions and acceptance markers, feature continuity with `FEATURE_STATUS.md`, versioned skill profiles that cannot grant authority, artifact provenance, directory-policy discovery, issues, recipes, and dependency-aware verification.
- Added protected generated `START_HERE.md`/`NEXT.md` cards and project/session/state-version context delivery with mandatory paging and explicit omitted IDs.
- Added observed change provenance with `UNKNOWN` as the unauthenticated default and hash-confirmed one-to-one rename detection.
- Added journaled `propose → validate → commit`, proposal-hash binding, stale-base rejection, per-file atomic replacement, backups, and roll-forward recovery.
- Added 11 acceptance tests, a reproducible full demo, migration/threat-model documents, and a deterministic reference-token benchmark. The benchmark is not a provider billing-token claim.
- Fixed Windows portability in Ghost/Scar test fixtures and stabilized environment action provenance by reusing an explicitly captured profile.
- Kept the version in development status; tests alone do not authorize a final 1.0 release.

## v1.0.0-dev — Hierarchical event maps

- Added SQLite event indexing for changes found by fast metadata scans and full checkpoints, with daily, weekly, monthly, and yearly UTC navigation views.
- Added paged `state events` and full checkpoint `state files` commands, plus an explicit `state deep-scan` alias for full-tree verification.
- Added a budgeted daily-map summary and up to five recent observed file events to agent resume context; resume no longer hashes the full tree.
- Added tests for change history, pagination, period boundaries, and map hierarchy.
- Routine continue records metadata-triggered changes and reuses hashes for unchanged files; a full-hash reconciliation is scheduled weekly. Same-size/same-mtime changes can be missed until reconciliation, and OS filesystem watching is not implemented.
- Repaired seven agent bootstrap/skill/launcher files whose `AI/run.py` commands had been split across lines; added a regression check.
- Explicitly close SQLite connections in event-map and coordination-context reads; the test suite passes with `ResourceWarning` treated as an error.
- Set a benchmark target of at least 35% average total-token savings on resumed tasks, with correctness preserved; marked as unmeasured until a controlled comparison is run.

## v1.0.0-dev — Audit hardening

- Replaced caller-selected coordination authority with an operator-managed Policy Root and per-agent credential checks; agents cannot approve their own decisions.
- Added operator-pinned Policy Root path/content hash with explicit admin-only initialization and rotation; task creation requires an authenticated creator with minimum authority.
- Removed caller-controlled clock values from lease APIs; added expiring leases, renewal and takeover after expiry, and concurrent overlapping-scope claim coverage.
- Anchored Scar event count and head hash in a sidecar and knowledge checkpoints to detect tail truncation when an anchor is retained.
- Made `state verify` check the Scar ledger against the latest checkpoint anchor.
- Bounded Ghost wake responses with byte paging and hash coverage for record metadata.
- Closed SQLite connections explicitly and synchronized the test status reports at 50 passing tests.
- Documented the OS permission boundary: local policy files, ledgers, and anchors are not protected from a process with equal or higher OS privileges.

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

## 1.0.0.dev2
Workspace context selects task/step skills and source-checked notes.

## 1.0.0.dev3
Per-chat focus, activity roster, dependency checks, scoped note replacement and advisory skill actions. See docs/FOCUS_UA.md in the package.

## 1.0.0.dev4 — Story continuity
Timed shot cards, reference images, editorial review queue and optional ffprobe duration checks. See docs/STORY_UA.md.
