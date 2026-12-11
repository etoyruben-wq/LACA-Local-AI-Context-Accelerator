# LACA 1.0.0.dev1 Release Notes

This package is a development candidate that continues the preserved 0.9 baseline and earlier 1.0-development work. It is not a final 1.0 release.

## Added

- multi-project registry with stable passports, aliases, active-project switching, and ambiguity failures;
- project-local immutable specification revisions and explicit acceptance;
- persistent feature, skill, artifact, issue, recipe, verification, session, and change records;
- generated continuation cards with manual-edit conflict protection;
- mandatory-context paging and per-session delivered-content accounting;
- `propose → validate → commit`, two stale-base checks, validation/proposal hash binding, backups, durable journal, and recovery;
- full demo and 11 acceptance tests including 20-project isolation, concurrent proposals, and simulated partial commit;
- reference-token repeated-context benchmark with explicit provider-token boundary;
- workspace, transaction, migration, benchmark, and threat-model documentation.

## Compatibility

Existing scan/continue/state/event/Ghost/Scar/environment/coordination/V-PACK and 0.9 retrieval/project-tool behavior is retained. New state is additive under `AI_STATE/workspace`.

## Known limits

- application checks are not an OS security boundary;
- actor strings are not authenticated identities;
- multi-file changes use journaled recovery rather than filesystem-wide atomicity;
- external writes are detected after the fact;
- the benchmark's public tokenizer is not a model billing tokenizer;
- broader platform and real-project acceptance remain release-gate work.

