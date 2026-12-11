---
name: laca-antigravity-bootstrap
summary: Bootstrap Antigravity into LACA project memory and continue mode.
---

# LACA Antigravity Bootstrap

Use when the user says `LACA`, `continue`, `продовжити`, `start`, or when the project contains an `AI` folder.

1. Open `AI/SKILL_PROTOCOL.md`.
2. Treat `AI/`, `AI_OUT/`, and `AI_STATE/` as LACA tool/state/output folders, not as the host project.
3. Read the task file. If it is empty, ask the user for the exact host-project task.
4. Run `py AI\run.py continue`.
5. Read `AI_OUT/context_state.vmem`, `AI_OUT/action_points.tsv`, and `AI_OUT/context_report.md`.
6. Check graph and mistake memory when relevant.
7. Make one focused host-project change.
8. Create `RESULT.vmem` and run `py AI\run.py result`.
