# First-run instruction for AI agent

1. Read `AI/TASK.md` or `AI/ТЗ_UA.md`. If the task is empty or template-only, ask the user for the exact host-project task before editing.
2. Run:

```bat
py AI\run.py scan
```

If `py` is not available, run:

```bat
python AI\run.py scan
```

3. Read:

```text
AI_OUT/context_state.vmem
AI_OUT/action_points.tsv
AI_OUT/context_report.md
AI_OUT/current_task.md
AI_OUT/attention_guide.md
AI_OUT/last_transformer_stamp.md
AI_OUT/mistake_report.md
```

4. Treat `AI/`, `AI_OUT/`, and `AI_STATE/` as LACA tool folders, not as the target project.
5. Do one focused host-project action only.
6. Create `RESULT.vmem`.
7. Run:

```bat
py AI\run.py result
```

This records the Agent Trace Stamp and mistake memory.

Optional public toolkit checks: `py AI\run.py metrics .`, `py AI\run.py prioritize .`, `py AI\run.py toolkit-benchmark`.
