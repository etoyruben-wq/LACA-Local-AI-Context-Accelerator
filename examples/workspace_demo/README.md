# LACA Workspace Demo

This self-contained demo creates a temporary project, registers it, records and accepts a specification, preserves feature and skill continuity, records a verification recipe, performs a validated transaction, and runs the repeated-context benchmark.

From the package root:

```powershell
py -3 -B examples\workspace_demo\run_demo.py --output reports\DEMO_RUN.json
```

The temporary project is removed after the run. The JSON report contains only stable statuses, IDs, counts, and benchmark measurements; it does not retain the temporary absolute path.

The demo does not claim OS-level isolation or final-release readiness. It exercises the application protocol described in `AI/WORKSPACE_1_0.md` and `AI/VALIDATE_COMMIT.md`.

