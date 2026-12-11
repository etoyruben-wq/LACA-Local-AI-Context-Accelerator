# Context Savings Benchmark

The development target is at least 35% average context-token savings on repeated tasks while preserving mandatory correctness context. The target is not a release claim.

Run:

```powershell
laca workspace --root examples/workspace_demo benchmark `
  --task "resume implementation" `
  --task "verify the accepted requirement" `
  --task "prepare the next action" `
  --output reports/TOKEN_BENCHMARK.json
```

The harness compares each task plus the available human-facing project documents against the task plus the project-scoped resume packet. It uses the public deterministic `laca.workspace.reference_token_count` tokenizer (`word or punctuation` tokens), records both counts per task, verifies that no mandatory context was omitted, and reports the arithmetic mean.

This is a reproducible context-size measurement, not an OpenAI or other model billing tokenizer. Therefore the report may establish the package's reference-token result, but it must not be presented as measured provider billing savings. A provider-specific result requires pinning that provider's tokenizer/model and rerunning the same task corpus.

If mandatory items exceed the configured packet budget, the run is `INCOMPLETE` rather than a savings pass. Paging is a runtime safety mechanism, not permission to hide required context in the benchmark.

