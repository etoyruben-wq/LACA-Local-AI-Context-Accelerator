# LACA — Local AI Context Accelerator

**Version:** 1.0.0-dev10 (Dynamic Perimeter)
**Status:** Active Development  
**License:** PolyForm Noncommercial License 1.0.0

A local-first context compression and evidence retrieval toolkit for AI coding agents.

## 🎯 What is LACA?

LACA is a project memory harness that helps AI agents understand and work with codebases more effectively. It:

- **Maps your project** → Creates a persistent project structure map
- **Remembers tasks** → Reads and tracks task files (TASK.md / ТЗ_UA.md)
- **Understands code** → Builds a code graph (functions, classes, imports, calls)
- **Tracks progress** → Records agent actions and mistakes
- **Retrieves evidence** → Local SQLite evidence store with FTS5 search
- **Generates context** → Creates optimized context for AI agents
- **Analyzes metrics** → Code complexity, LOC, dependencies
- **Validates state** → Project Guard v2, conflict detection, deduplication

## 🆕 What's New in v1.0.0-dev10

- **Dynamic context TTL** — `ssd-context-v1` expires stale context and rejects stale agent operations.
- **Strict execution state** — `ssd signal-done` rejects contracts outside `EXECUTING`; `ssd abort` remains available for recovery states.
- **Real chat patch vectors** — Markdown fences, Windows paths, spacing, and deterministic patch parse errors are covered.
- **Cross-platform LF parity** — Canonical context bytes use ASCII-safe sorted LF content.
- **Micro-skill TTL** — Skills age into `STALE` after 30 days and reactivate after 3 sessions.
- Download the complete development build: [LACA-1.0.0-dev10.zip](LACA-1.0.0-dev10.zip)

## Previous release: v0.9.0

### Local Evidence Retrieval System
- **SQLite Evidence Store** — Local, deterministic knowledge base
- **Exact ID & Phrase Lookup** — Precise retrieval without semantic models
- **FTS5 Lexical Search** — Full-text search with bounded fallback
- **Reciprocal Rank Fusion** — Smart result ranking from multiple sources
- **Duplicate Guard** — Cross-channel amplification detection
- **Freshness Filtering** — Lifecycle & staleness awareness
- **Contradiction Detection** — Identifies conflicting evidence
- **Smart Abstention** — Refuses stale/insufficient/contradictory data

### Advanced Tools
- **Code Analyzer v2** — Deep dependency analysis
- **Metrics Collector** — Project statistics (LOC, complexity, coverage)
- **Task Prioritizer** — Smart file priority recommendations
- **Context Optimizer** — Extractive compression for large codebases
- **State Merger** — Conflict-aware JSON state merging with reports
- **Project Guard v2** — Enhanced architecture validation
- **Manifest Generator** — SHA256 tracking for auditing
- **Toolkit Benchmark** — Performance profiling

## 🚀 Quick Start

### 1. Copy AI folder to your project
```bash
your-project/
├── AI/          # ← Copy LACA here
├── src/
├── README.md
└── ...
```

### 2. First command
```bash
py AI\run.py scan
```

### 3. Continue from saved state
```bash
py AI\run.py continue
```

## 📋 Core Commands

| Command | Purpose |
|---------|---------|
| `py AI\run.py scan` | Initial project scan |
| `py AI\run.py continue` | Continue from saved state |
| `py AI\run.py graph` | Build/update code graph |
| `py AI\run.py status` | Show current status |
| `py AI\run.py analyze-code .` | Advanced code analysis |
| `py AI\run.py metrics .` | Generate project metrics |
| `py AI\run.py prioritize .` | Task prioritization |

## 📚 Evidence Retrieval Commands

```bash
# Initialize local evidence database
py AI\run.py retrieval-init AI_STATE\evidence.db

# Add evidence records from JSON
py AI\run.py retrieval-add AI_STATE\evidence.db records.json

# Search evidence
py AI\run.py retrieval-search AI_STATE\evidence.db "search query"

# With deterministic vector plumbing (validation only)
py AI\run.py retrieval-search AI_STATE\evidence.db "query" --test-vectors
```

## 🛠️ Advanced Tools

```bash
# Code analysis
py AI\run.py analyze-code .

# Project metrics
py AI\run.py metrics .

# Task prioritization
py AI\run.py prioritize .

# Context optimization
py AI\run.py optimize-context notes.txt --max-chars 4000

# State merging
py AI\run.py merge-state base.json branch_a.json branch_b.json

# Project validation
py AI\run.py guard-v2 .

# Manifest generation
py AI\run.py manifest . --output AI_OUT\manifest.json

# Changelog generation
py AI\run.py changelog old_manifest.json new_manifest.json

# Benchmark
py AI\run.py toolkit-benchmark
```

## 📁 Generated Outputs

### Transient Context
```
AI_OUT/
├── context_state.vmem          # Compressed context
├── action_points.tsv           # Next steps
├── context_report.md           # Analysis report
├── code_graph.json             # Code structure
├── graph.html                  # Visual code graph
├── manifest.json               # SHA256 audit trail
└── mistake_report.md           # Known issues
```

### Persistent State
```
AI_STATE/
├── project_map.json            # Project structure map
├── change_log.jsonl            # All changes
├── result_history.jsonl        # Previous results
├── agent_trace.jsonl           # Agent actions
├── mistake_memory.jsonl        # Learned mistakes
└── evidence.db                 # SQLite evidence store
```

## 🏗️ Architecture

```
LACA = project_map + task + code_graph + agent_trace 
     + mistake_memory + skill_protocol + evidence_retrieval
     + code_analyzer + metrics + prioritizer + guard_v2
```

## 🛡️ Governance Principles

```
retrieved ≠ eligible ≠ trusted
```

- ✅ Evidence must pass eligibility checks
- ✅ Duplicate retrieval paths don't create independent evidence
- ✅ Stale/expired/deleted records are excluded
- ✅ Contradictions remain visible
- ✅ LACA abstains when evidence is insufficient
- ✅ Vector backends are optional and don't auto-download
- ✅ No network access, telemetry, or automatic model downloads

## 📚 Documentation

- **[INSTALL.md](INSTALL.md)** — Installation & setup
- **[AGENTS.md](docs/AGENTS.md)** — AI agent integration
- **[RELEASE_NOTES_v0.9.0.md](RELEASE_NOTES_v0.9.0.md)** — Latest features
- **[PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md)** — Project layout
- **[docs/](docs/)** — Additional documentation

## 🔑 Key Features

✅ **Local-First** — All processing happens locally  
✅ **Evidence-Based** — Transparent retrieval with provenance  
✅ **Project-Aware** — Excludes LACA folders from project context  
✅ **Multi-Language** — English & Ukrainian support  
✅ **Extensible** — Skill Protocol for custom agent behaviors  
✅ **Deterministic** — Reproducible results, no randomness  
✅ **Persistent** — Maintains project memory across sessions  
✅ **Transparent** — All outputs are human-readable JSON/Markdown  

## 🛠️ System Requirements

- **Python 3.8+**
- **Windows / Linux / macOS**
- **SQLite3** (built-in)
- **Tree-sitter** (optional, for advanced analysis)

## 📜 License

Licensed under the **PolyForm Noncommercial License 1.0.0**

- ✅ Free for research and non-commercial use
- ✅ Modify and distribute for non-commercial purposes
- ❌ Commercial use requires written permission

See [LICENSE](LICENSE) for full terms.

## 👤 Author

**Ruben Galstyn** (etoyruben-wq)

---

**Questions?** Check the [docs/](docs/) folder or review the release notes.

**Ready to use?** Start with [INSTALL.md](INSTALL.md)
