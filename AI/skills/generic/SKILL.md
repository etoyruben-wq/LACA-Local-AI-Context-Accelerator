---
name: laca-project-memory
summary: Use LACA project memory before editing a host project that contains an AI folder.
---

# LACA Project Memory Skill

1. Read `AI/SKILL_PROTOCOL.md`.
2. Treat `AI/`, `AI_OUT/`, and `AI_STATE/` as tool/state/output folders, not as the host project.
3. Read `AI/TASK.md` or `AI/ТЗ_UA.md`. If the task is empty, ask the user for the exact host-project task.
4. Run `py AI\run.py continue`.
5. Read `AI_OUT/context_state.vmem`, `AI_OUT/action_points.tsv`, `AI_OUT/context_report.md`, and `AI_OUT/current_task.md`.
6. Check `AI_OUT/mistake_report.md`.
7. Make one focused host-project change.
8. Create `RESULT.vmem` and run `py AI\run.py result`.
