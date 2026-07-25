# Release notes — LACA v0.8.8 Public Host Project Scope Guard

LACA v0.8.8 fixes agent focus and host-project scope.

## New in v0.8.8

- Host Project Scope Guard.
- `AI/`, `AI_OUT/`, and `AI_STATE/` are excluded from scans and project maps.
- Empty task guard: if `TASK.md` / `ТЗ_UA.md` is empty or template-only, the agent asks the user for the exact host-project task instead of evaluating LACA.
- File Time Axis in `project_map.json` and `action_points.tsv`.
- Stronger Skill Protocol, Codex, Antigravity, Cursor, and generic agent instructions.

## Purpose

The agent must use LACA as navigation and memory, not confuse LACA with the user’s actual project.

