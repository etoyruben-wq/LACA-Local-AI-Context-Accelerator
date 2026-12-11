# LACA Retrieval Governance

Pipeline:

```text
evidence records
→ exact / FTS5 / optional vectors
→ lifecycle and provenance eligibility
→ contradiction filtering
→ duplicate-safe eligible-only fusion
→ ranked results or abstention
```

The deterministic vector backend is a plumbing test backend, not a semantic model.

## Record JSON example

```json
[
  {
    "record_id": "doc-1",
    "content": "A bounded parser checks length before copying.",
    "source_id": "manual",
    "language": "en",
    "status": "active",
    "provenance": {
      "path": "docs/manual.md"
    }
  }
]
```

## Commands

```bat
py AI\run.py retrieval-init AI_STATE\evidence.db
py AI\run.py retrieval-add AI_STATE\evidence.db records.json
py AI\run.py retrieval-search AI_STATE\evidence.db "bounded parser"
py AI\run.py retrieval-status AI_STATE\evidence.db
py AI\run.py toolkit-benchmark
```
