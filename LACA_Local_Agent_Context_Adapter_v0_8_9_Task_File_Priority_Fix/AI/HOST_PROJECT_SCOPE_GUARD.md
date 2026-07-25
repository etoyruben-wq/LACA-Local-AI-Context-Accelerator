# Host Project Scope Guard

LACA is the tool layer, not the target project.

During scan, continue, graph, and skill workflows, the folders below are excluded from host-project analysis by default:

```text
AI/
AI_OUT/
AI_STATE/
```

Agents must use these folders as navigation/state/output only.

If the user asks about “the project”, “the code”, “the repository”, or “the architecture”, the target is the host project outside the LACA folders.

Only evaluate or modify LACA itself when the user explicitly asks to update LACA.

## Empty task behavior

If the task file is empty or contains only template text, the agent must not guess a large implementation and must not evaluate LACA. It should ask the user for the exact host-project task or produce only a safe read-only host-project status summary.
