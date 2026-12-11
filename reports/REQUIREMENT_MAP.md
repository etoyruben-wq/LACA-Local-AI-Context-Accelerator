# LACA 1.0.0.dev5 Requirement Map

Status: implemented as an unpublished development candidate. Overall acceptance is **PARTIAL** only because long-path execution is unavailable on this Windows host and direct external writes remain an OS boundary.

| # | Requirement | Implementation evidence | Windows verification | Status / boundary |
|---:|---|---|---|---|
| 1 | Preserve dev4 and source ZIP | `PACKAGE_HANDOFF.json`; fixed input SHA-256 values; work performed in a separate tree | Input hashes rechecked | PASS |
| 2 | Output fingerprints and reverse file→producer→consumer index | `ProjectWorkspace.begin_verification`, `record_verification`, `verification_graph` | selective step-3/step-4 test; step-5 unaffected | PASS |
| 3 | Missing-before, verified, modified, deleted, promised output absent | `output_states`, `before_status`, `MISSING_AFTER_CLAIMED_SUCCESS` | exit-0/missing-output and rename/delete tests | PASS |
| 4 | Reported result distinct from observed execution | `observation_kind`, command, exit code, environment and evidence states | legacy/reported UNKNOWN test | PASS |
| 5 | Resume point-check and explicit dependency propagation | `stale_verifications` causal chains, gaps and cycle visited-set | reverse graph test | PASS |
| 6 | Separate task, operation, effect and session visibility state | `ContinuityLedger.tasks` and `continue_task` decisions | lost-response three-decision test | PASS |
| 7 | Finished task does not rerun; new task needs explicit intent | `ACCEPT_COMPLETED_NO_RERUN`; completed-task refusal | repeated continue hash/side-effect checks | PASS |
| 8 | Who/lease/spec revision/owner; session ID is not credential | capability lease hash, `continuity-who`, intent ledger | wrong session-as-token rejected | PASS |
| 9 | Two processes, one task/target, competing revisions | SQLite `BEGIN IMMEDIATE`; append-only intents; workspace file lock | spawn barrier tests | PASS |
| 10 | Preserve both intents and refusal reason | `intents` table and `CONFLICT_REFUSED` proposal state | concurrent revision and commit tests | PASS |
| 11 | Validate journal before replay; preserve forensics | `journal_sha256`, structural/path/hash checks, `recovery-blocked.json` | corrupt and missing-digest tests | PASS |
| 12 | Kill before write, between files, after result | real spawned children terminated at three points | double continue/recover, hashes and side-effect count | PASS |
| 13 | Unicode/spaces, path case, locked file, write error | normalized relative paths; Windows exclusive handle test | all listed scenarios | PASS |
| 14 | Long path | ordinary `pathlib`/Win32 path handling | host has `LongPathsEnabled=0`; actual test skipped after WinError 3 | NOT_RUN |
| 15 | Migration from copied dev4 state | `run_dev5_migration_acceptance.py` | actual pristine dev4 process/state copy opened by dev5 | PASS |
| 16 | Native regression | 81 inherited + 12 dev5 tests | 93 discovered; 92 pass; 1 skip; 0 fail/error | PASS_WITH_NOT_RUN |
| 17 | Direct external-write limit | recovery guide documents observe/revalidate boundary | controlled error covered; equal-privilege prevention unavailable | PARTIAL |
| 18 | No publication/final claim | version remains `1.0.0.dev5`; reports deny approval | package review | BLOCKED by scope |

Future items reserved by the handoff were not implemented: backup/restore, secret prevention, Git binding, fork/archive/multiple releases, human authentication, Scar conditions, undo accepted changes, cross-project dependencies, V-PACK import, and tracker synchronization.
