# Workspace Threat Model and Limits

## Protected by application checks

- project-relative path containment;
- per-project state roots and stable passports;
- immutable numbered spec and skill revisions;
- stale-base checks before validation and immediately before commit;
- exact proposal-hash binding for validation;
- per-file atomic replacement, durable journal, backups, and recovery checks;
- content hashes for files, artifacts, verification inputs, and changes;
- explicit ambiguity failures for project aliases;
- rejection of authority/permission fields in skill metadata;
- manual-edit detection for generated continuation cards.

## Not protected

- processes with the same or greater OS account permissions can edit project files, state, ledgers, policy files, or anchors;
- actor and validator strings in workspace records are attribution claims, not cryptographic identities;
- the workspace module does not grant, authenticate, or elevate authority;
- multi-file commits are recoverable but not one filesystem-wide atomic transaction;
- direct external writes are observed after the fact, not blocked;
- clock values and host metadata are observational;
- the reference token benchmark is not provider billing;
- no remote agent/chat control, cloud synchronization, or hidden telemetry is implemented;
- a power loss or storage failure can exceed Python/OS fsync guarantees of the underlying filesystem.

Use OS access control, version control, backups, protected coordination Policy Roots, retained Scar anchors, and independent review when the project risk requires stronger guarantees.

## SSD Enforcement Layer (v1.0.0.dev8)

When deployed with `scripts/setup_acl.ps1` (separate OS account `LACA_Agent` vs `LACA_Verifier`) and `LACA_COORD_ADMIN_TOKEN`:

| Threat | Level A (NTFS ACL) | Level B (Staging + Isolated Overlay Verifier) |
|---|---|---|
| Agent writes directly to `CANON/` or `tests/` | Blocked by NTFS `(W,D,DC)` deny | Detected by `scope.baseline` SHA-256 gate |
| Agent writes directly to `src/` outside contract | Blocked by NTFS read-only `src/` | Rejected as `direct_live_write_bypassed_staging` |
| Agent marks its own contract `PASS` | Blocked (`LACA_COORD_ADMIN_TOKEN` + file ACL) | Verifier runs as separate account/process |
| Agent clears `HALT` via `economizer loop-reset` | Blocked (`@require_admin_token`, exit 13) | Logged in `ssd_admin_audit` |
| Agent bypasses Loop Guard by tweaking flags (`-O2` -> `-O3`) | Tracked in `ssd_acceptance_loop` by `(contract_key, acceptance_idx)` | Auto-forces `revert_and_block` at streak >= 3 |
| Agent tampers with `backups/` | Blocked by NTFS full deny on `backups/` | Pre-revert SHA-256 check halts on mismatch |

## Zero-SQLite Agent Boundary (v1.0.0.dev9)

- `AI_STATE/` and `backups/` are locked `NOACCESS` (`Deny F`) for `LACA_Agent` on Windows 11 (`scripts/setup_acl.ps1`) and masked by `0000` `tmpfs` under `bwrap` on Linux (`scripts/run_bwrap_agent.sh`), blocking direct SQLite mutation and WAL/SHM poisoning.
- Agent CLI commands (`ssd context`, `ssd start`, `ssd signal-done`, `ssd abort`) and `scripts/apply_patch.py` never open `AI_STATE/*.sqlite`; they read `AI_OUT/context_state.json` and write verified markers in `staging/contract-<id>/`.

## Dynamic Perimeter & Platform Scope (v1.0.0.dev10)

- Linux: bwrap (scripts/run_bwrap_agent.sh) provides read-only filesystem isolation but NOT account isolation — this is a known gap deferred to dev11.
- `AI_OUT/context_state.json` carries `expires_at_ms` (default 60s TTL, configurable via `contract.context_ttl_ms`); stale projections fail closed with `STALE_CONTEXT` (`exit 13`).
- `context_state.json` is written in binary mode (`wb`) using canonical ASCII-safe LF JSON (`ensure_ascii=True`, `sort_keys=True`) so `context_state_sha256` is invariant across Windows CRLF and Linux LF environments.
- `Micro-Skills` in `economizer.sqlite` carry `ttl_days` (default 30) and `activated_at_ms`; expired rules automatically transition to `STALE` and are excluded from agent context until re-confirmed across `k=3` sessions.
