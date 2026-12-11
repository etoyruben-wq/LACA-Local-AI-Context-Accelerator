# Migration to the 1.0 Workspace Development Layer

## From 0.9

1. Keep the original 0.9 package or archive as a rollback reference.
2. Replace only the drop-in `AI` folder or install the new Python package in a separate environment.
3. Run existing `status`, `scan`, `continue`, `graph`, and `skill` flows unchanged.
4. Run `workspace init` to create the new isolated records.
5. Register canonical requirements as specification revision 1. Do not convert historical notes into accepted requirements without review.
6. Register known features and artifacts with honest current states. Missing verification is not `VERIFIED`.
7. Add real build/test recipes and record a fresh verification result.
8. Generate the continuation cards and inspect them before relying on automated resume context.

## From earlier 1.0-development packages

Knowledge checkpoints, event maps, Ghost, Scar, environment, coordination, and V-PACK projections remain in their existing locations and formats. The workspace layer is additive under `AI_STATE/workspace`. No automatic destructive migration is performed.

The old `AI_STATE/change_log.jsonl` records parsed RESULT metadata; the new `AI_STATE/workspace/changes.jsonl` stores path-level observed provenance. They are intentionally separate. Import old claims only after a human maps them to project/spec/requirement IDs.

## Rollback

Stop using `project`/`workspace` commands and restore the preserved package. Host files committed through a transaction remain ordinary project changes; use the transaction backups and project version control to review/revert them. Do not delete `AI_STATE/workspace/transactions` until all interrupted commits have been resolved.

## Development-release boundary

Passing the included tests is necessary but not sufficient to publish final `1.0.0`. A release review must verify platform coverage, provider-specific token claims (if any), documentation, package manifest, threat model, and an independent acceptance run on real projects.

