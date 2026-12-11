# LACA Agent Bootstrap

For an AI coding agent entering a project with an `AI` folder.

Important: `AI/`, `AI_OUT/`, and `AI_STATE/` are LACA tool/state/output folders. They are not the target host project unless the user explicitly asks to update LACA.

1. Read `AI/TASK.md` or `AI/ТЗ_UA.md`.
2. If the task is empty or template-only, ask the user for the exact host-project task.
3. Run:

```bat
py AI\run.py continue
```

Then read:

```text
AI_OUT/context_state.vmem
AI_OUT/action_points.tsv
AI_OUT/context_report.md
AI_OUT/current_task.md
AI_OUT/attention_guide.md
AI_OUT/mistake_report.md
```

After the action, create `RESULT.vmem` and run:

```bat
py AI\run.py result
```
