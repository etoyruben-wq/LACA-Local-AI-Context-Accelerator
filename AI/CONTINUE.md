# Continue instruction for AI agent

For the canonical dev5 task/operation recovery protocol, read `AI/RECOVERY_DEV5_UA.md`. A finished task stays finished; an independent next task requires an explicit new intent. Never use session silence as executor-death evidence, and never treat `session_id` as a credential.

1. Read `AI/TASK.md` or `AI/ТЗ_UA.md`. If the task is empty or template-only, ask the user for the exact host-project task before editing.
2. Run:

```bat
py AI\run.py continue
```

If `py` is not available, run:

```bat
python AI\run.py continue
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

4. Continue from the saved project map. Do not start from zero.
5. Treat `AI/`, `AI_OUT/`, and `AI_STATE/` as LACA tool folders, not as the target project.
6. If `mistake_report.md` contains a failed action, do not repeat it unless the user explicitly asks or the conditions changed.
7. Do one focused host-project action.
8. Create `RESULT.vmem`.
9. Run:

```bat
py AI\run.py result
```
