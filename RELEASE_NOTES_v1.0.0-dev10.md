# LACA v1.0.0-dev10 — Dynamic Perimeter

Development release published 2026-12-11.

## Highlights

- Added `expires_at_ms` to `ssd-context-v1` with a default 60-second TTL and configurable `contract.context_ttl_ms`.
- Added strict contract-state handling for `ssd signal-done` and preserved `ssd abort` as an escape hatch.
- Added real chat patch vectors for Markdown fences, Windows path normalization, spacing, and deterministic parse errors.
- Added cross-platform LF canonicalization for context SHA verification.
- Added 30-day micro-skill TTL, stale filtering, and three-session reactivation.
- Documented the Linux `bwrap` read-only filesystem boundary.

## Artifact

- [LACA-1.0.0-dev10.zip](LACA-1.0.0-dev10.zip)
- SHA256: `3b41f7c36d13e7f1ec4ecd6a618ebc586e0daaefb7c1f65b0277bcfd58701e48`
