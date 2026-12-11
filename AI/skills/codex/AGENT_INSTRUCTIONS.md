# LACA instructions for Codex-style agents

If the repository contains an `AI` folder:

- Read `AI/SKILL_PROTOCOL.md` and the current task file.
- Treat `AI/`, `AI_OUT/`, and `AI_STATE/` as LACA tool/state/output folders, not as the host project.
- If the task file is empty or placeholder-only, ask the user for the exact host-project task instead of evaluating LACA.
- Run `py AI\run.py continue`.
- Use `AI_OUT/action_points.tsv` as the first host-project file list.
- Use `AI_OUT/code_graph.json` and `AI_OUT/attention_guide.md` for routing.
- Check `AI_OUT/mistake_report.md` before repeating actions.
- Preserve the host project's native architecture.
- At the end, write `RESULT.vmem` and run `py AI\run.py result`.
