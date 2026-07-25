# Release notes — LACA v0.8.9 Task File Priority Fix

LACA v0.8.9 is a bugfix release. No new features, no new files — one real
bug fixed in task-file selection.

## The bug (v0.8.8 and earlier)

`AI/ТЗ_UA.md` ships as a template and always contains non-empty placeholder
text. `read_task_document()` picked the *first existing, non-empty* file from
`TASK_FILE_CANDIDATES = [ТЗ_UA.md, TASK.md, TASK.txt]` and returned
immediately. If a user wrote their real task into `AI/TASK.md` but left the
shipped `AI/ТЗ_UA.md` template untouched, LACA read the template and silently
ignored `TASK.md` — the user's actual task never reached
`context_state.vmem`, `current_task.md`, or the Skill Protocol context.

The empty-task guard would still report `task_empty: true` in this
situation, but for the wrong reason: it looked empty because LACA was
reading the untouched template, not because the user hadn't written a task.

## The fix

- `read_task_document()` now checks every candidate file's content, not just
  the first one that exists. The first candidate containing a **real**
  (non-template) task wins, regardless of its position in the candidate
  list.
- If no candidate has real content, LACA falls back to the first non-empty
  candidate (so the existing empty/template-task guard behavior is
  unchanged for genuinely empty projects).
- If no task file exists at all, the generic default task is used, same as
  before.
- Template detection is now shared between task-file selection and task
  summarization via `is_template_only_text()` / `BOILERPLATE_MARKERS`, so
  the two can't disagree about what counts as "template-only" text.

## Compatibility

- No output file formats changed.
- No CLI flags changed.
- Existing projects where only one task file exists, or where the user
  writes into `AI/ТЗ_UA.md` directly, behave exactly as before.
- Projects where the user filled in `AI/TASK.md` while leaving the shipped
  `AI/ТЗ_UA.md` template in place will now correctly pick up `TASK.md`.

## Verified

Manually tested three scenarios end-to-end with `AI/run.py scan`:

1. Real task in `TASK.md`, untouched template in `ТЗ_UA.md` → `TASK.md` is
   now selected (`task_empty: false`).
2. Only the untouched template `ТЗ_UA.md` present → correctly flagged
   `task_empty: true` (unchanged behavior).
3. No task file at all → generic fallback task (unchanged behavior).
