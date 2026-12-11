# Installation

1. Download or clone this repository.
2. Copy the `AI` folder into the root of the project you want an AI agent to work on.
3. Edit `AI/TASK.md` or `AI/ТЗ_UA.md`.
4. Ask the agent to follow the instruction in the `AI` folder.

No global installation is required. LACA is designed as a drop-in project folder.

## Windows

```bat
py AI\run.py scan
py AI\run.py continue
py AI\run.py graph
py AI\run.py skill
```

## Python fallback

If `py` is not available:

```bat
python AI\run.py scan
python AI\run.py continue
```

## LACA v0.9.0 public toolkit commands

Local evidence database:

```bat
py AI\run.py retrieval-init AI_STATE\evidence.db
py AI\run.py retrieval-add AI_STATE\evidence.db examples\evidence_records.json
py AI\run.py retrieval-search AI_STATE\evidence.db "bounded parser"
```

Project tools:

```bat
py AI\run.py analyze-code .
py AI\run.py metrics .
py AI\run.py prioritize .
py AI\run.py guard-v2 .
py AI\run.py toolkit-benchmark
```

The deterministic vector option is a plumbing test backend, not a semantic model.

