# Changelog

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

## 1.0.0.dev5 — recovery truth and output-aware verification

- Added pre/post output fingerprints, observed-vs-reported execution evidence, missing-promised-output failure, reverse producer/consumer indexing, and cycle-safe selective reverify.
- Added a durable SQLite continuation ledger with accepted spec revision, task/operation/effect state, owner, capability lease, preserved competing intents, artifact point-checks, and idempotent completed-task handling.
- Added cross-process workspace locking and explicit conflict refusal records for competing commits.
- Added hash-bound commit journals, pre-replay structural/path/hash validation, and forensic `recovery-blocked.json` without rewriting project targets.
- Added native Windows concurrency and real child-process kill-point tests. This remains an unpublished development candidate.

## 1.0.0.dev1 — multi-project workspace and safe continuation

- Added isolated project passports, immutable specs, feature/skill/artifact continuity, generated continuation cards, and session-aware context delivery.
- Added dependency-stale verification and journaled validated commits with stale-base conflict rejection and crash recovery.
- Added acceptance coverage for 20 projects, concurrent edits, manual-card conflicts, context paging, and partial multi-file recovery.
- Added reproducible demo, benchmark, migration, transaction, and threat-model documentation.
- This is a development candidate; it is not published or represented as final 1.0.

## 1.0.0 development

- Added an allowlisted host environment profile for OS/distribution, architecture, shell, Python, selected compilers/runtimes/build tools, and declared project constraints.
- Normal scan, continue, and boot refresh `AI_STATE/environment/latest.json` and write compact `AI_OUT/environment_context.md`; resume context and the V-PACK projection can reference the profile.
- Added `env run` for explicit command/tool/language attribution, environment ID, exit code, stdout/stderr digests, and hashes for caller-declared input/output files.
- The wrapper records only commands launched through it and only files explicitly declared as inputs/outputs; it does not infer all file authorship or prove a tool's result is correct.
- Added a hash-chained, append-only Scar event ledger with append-only SQLite triggers, verify/list/deprecate commands, budgeted resume warnings, and V-PACK Scar handles. Deprecation appends history rather than replacing a Scar; reviewer identity is not authenticated.
- Documented the development boundary for local WORM behavior, project scope, replay, quarantine, and permissions: only Scar-ledger mutation guards are implemented; host-enforced sandboxing and full project replay are not.

## 1.0.0 development

- Added append-only local knowledge checkpoints, stable file anchors, and SHA-256 verification.
- Added added/modified/deleted deltas and budgeted resume context for agent startup.
- Added on-demand anchor reads for cold context and automatic resume/checkpoint integration in `AI/run.py`.
- Added a local shared-session ledger for human-assigned agent authority, exclusive path-scoped task claims, and approved decision proposals with conflict checks.
- Added an explicit read-only V-PACK projection bridge for typed project objects, base state, deltas, provenance, and Ghost handles.
- Added immutable exact Ghost records with cold listing, hash verification, on-demand wake, and source freshness status.
- Preserved the v0.9.0 baseline as a separate reference copy.

## 0.9.0

See `RELEASE_NOTES_v0.9.0.md`.

## 0.8.9

Task File Priority Fix and Host Project Scope Guard.
## 1.0.0-dev — hierarchical fast resume

- Resume now uses the checkpoint and event map without hashing the full project tree.
- `continue` reuses unchanged file hashes, records metadata-triggered file changes in the event maps, and schedules full-hash reconciliation weekly.
- Event records identify `fast_scan` versus `checkpoint`; deep scan remains available on demand.
- Fast scans still walk and stat eligible files; same-size/same-mtime content edits may be missed until deep reconciliation.
- Repaired seven broken agent launch-command references and closed event-map/resume SQLite connections explicitly.
- Added regression coverage for split launch commands; ResourceWarning-as-error test run passes.
