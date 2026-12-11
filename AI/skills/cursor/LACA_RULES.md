# LACA rules for Cursor-style agents

When the repository contains `AI/`, use LACA as the project memory layer:

1. Read `AI/SKILL_PROTOCOL.md`.
2. Do not treat `AI/`, `AI_OUT/`, or `AI_STATE/` as the target project.
3. Read `AI/TASK.md` or `AI/ТЗ_UA.md`. If it is empty, ask the user for the exact host-project task.
4. Run `py AI\run.py continue`.
5. Read `AI_OUT/context_state.vmem`, `AI_OUT/action_points.tsv`, `AI_OUT/current_task.md`, and `AI_OUT/attention_guide.md`.
6. Check `AI_OUT/mistake_report.md`.
7. Make one focused host-project change.
8. Record `RESULT.vmem` and run `py AI\run.py result`.
