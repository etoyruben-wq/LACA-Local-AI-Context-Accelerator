# LACA v0.9.0 Public Toolkit

v0.9.0 extends the public LACA release without changing its public identity or exposing project-specific private architecture.

## Added

### Retrieval and evidence governance

- SQLite evidence store.
- Exact ID and phrase search.
- SQLite FTS5 lexical retrieval.
- Optional embedding backend protocol.
- Deterministic test vector backend for plumbing tests only.
- Eligible-only reciprocal-rank fusion.
- Duplicate-amplification guard.
- Freshness and lifecycle filtering.
- Deduplication governance.
- Conservative contradiction detection.
- Explicit abstention.
- Typed evidence graph.
- Retrieval health checks.
- Optional reranker policy, disabled by default.

### Project intelligence tools

- Advanced Python code analyzer.
- Project metrics collector.
- Smart task prioritizer.
- Context optimizer.
- JSON state merger.
- Project Guard v2.
- SHA256 manifest builder.
- Manifest-based changelog generator.
- Public-tree denylist audit.

### Quality

- Added public regression tests.
- Added toolkit smoke benchmark.
- Corrected Ukrainian filenames in the ZIP.
- Removed a project-specific path example from the public code-graph documentation.
- Preserved Task File Priority Fix and Host Project Scope Guard.

## Public boundary

The package remains a generic public tool. It does not include private project-specific architecture, private datasets, private formulas, private hardware logic, or private memory formats.
