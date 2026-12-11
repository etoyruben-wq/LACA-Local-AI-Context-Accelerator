# AGENTS.md — LACA repository instructions

When working on this repository, preserve the public scope of LACA.

## Rules

- Do not add private project-specific architecture details.
- Keep multi-agent coordination generic and local-first: shared project ledger only; no private project architecture or remote chat control.
- Keep the package drop-in: users copy the `AI` folder into a project.
- Keep user-facing workflow simple.
- Preserve Unicode/Cyrillic support.
- Keep Skill Protocol generic and agent-independent.
- Keep `AI/`, `AI_OUT/`, and `AI_STATE/` out of host-project scans and project maps.
- LACA is the tool layer, not the target project, unless explicitly requested.
- Update `AI/CHANGELOG.md` and `README.md` when changing behavior.

## Test commands

```bat
py AI\run.py status
py AI\run.py scan
py AI\run.py continue
py AI\run.py graph
py AI\run.py skill
```

LACA 1.0 development includes optional local knowledge-state and shared-session coordination commands. Coordination works only when agent sessions share the same project directory and ledger; it does not launch or message remote agents.
