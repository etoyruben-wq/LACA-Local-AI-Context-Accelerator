# LACA — Project Structure Guide

## 📁 Directory Layout

```
LACA-Local-AI-Context-Accelerator/
│
├── README.md                           # Main documentation
├── LICENSE                             # PolyForm Noncommercial License
├── .gitignore                          # Git ignore rules
│
├── INSTALL.md                          # Installation instructions
├── RELEASE_NOTES_v0.8.8.md            # v0.8.8 Release notes
├── RELEASE_NOTES_v0.8.9.md            # v0.8.9 Release notes (latest)
│
├── docs/                               # Documentation folder
│   ├── GITHUB_DESCRIPTION.md          # GitHub repo description
│   ├── ARCHITECTURE.md                # System architecture (todo)
│   ├── API_REFERENCE.md               # API documentation (todo)
│   └── TROUBLESHOOTING.md             # Common issues (todo)
│
├── src/                                # Source code (todo)
│   └── laca/
│       ├── __init__.py
│       ├── cli.py                     # Command-line interface
│       ├── core.py                    # Core logic
│       ├── graph_builder.py           # Code graph builder
│       └── context_generator.py       # Context generation
│
├── config/                             # Configuration files (todo)
│   └── defaults.json
│
├── tests/                              # Test suite (todo)
│   ├── test_graph_builder.py
│   ├── test_context_generator.py
│   └── test_cli.py
│
└── AI/                                 # ⭐ Template AI folder (COPY TO YOUR PROJECT)
    ├── README.md                       # Instructions for agents
    ├── INSTRUCTION.md                  # How to use LACA
    ├── CONTINUE.md                     # Continue from saved state
    ├── AGENT_BOOTSTRAP.md              # Agent bootstrap template
    ├── SKILL_PROTOCOL.md               # Public Skill Protocol
    │
    ├── TASK.md                         # ⭐ YOUR TASK GOES HERE
    ├── ТЗ_UA.md                        # Ukrainian task template
    │
    ├── run.py                          # Main runner script
    │
    ├── RUN_SCAN.bat                    # Initial scan
    ├── RUN_CONTINUE.bat                # Continue from state
    ├── RUN_GRAPH.bat                   # Build code graph
    ├── RUN_RESULT.bat                  # Process results
    ├── RUN_STATUS.bat                  # Show status
    ├── RUN_TRACE.bat                   # Show trace
    └── RUN_SKILL_PROTOCOL.bat          # Generate Skill Protocol
```

## 🎯 Key Folders Explained

### `/AI` — Template Folder (Copy This!)
This is the **heart of LACA**. Copy the entire `AI/` folder to any project:

```bash
cp -r AI/ /path/to/your/project/
```

Then follow the instructions in `AI/README.md`.

### `/docs` — Documentation
- Architecture decisions
- API reference
- Troubleshooting guides
- Integration examples

### `/src` — Core Implementation
(To be populated) Contains the actual Python code for:
- Project scanning
- Code graph building
- Context generation
- Agent communication

### `/tests` — Quality Assurance
(To be populated) Unit tests ensuring reliability

## 🚀 How LACA Works

1. **Copy `/AI` folder** to your project root
2. **Read `AI/README.md`** and follow instructions
3. **Run `py AI/run.py scan`** to analyze your project
4. **Add your task** to `AI/TASK.md`
5. **Run agent commands** via batch files or Python CLI
6. **LACA maintains state** in `AI_STATE/` across sessions

## 📊 Output Files

When you run LACA commands, outputs go to:

```
AI_OUT/                    # Temporary context & reports
├── context_state.vmem     # Compressed context for agents
├── action_points.tsv      # Next steps to work on
├── code_graph.json        # Code structure in JSON
└── graph.html             # Visual code graph

AI_STATE/                  # Persistent project memory
├── project_map.json       # Project structure map
├── agent_trace.jsonl      # Agent action history
├── mistake_memory.jsonl   # Known issues to avoid
└── change_log.jsonl       # All changes made
```

## 🔄 Development Roadmap

- [ ] Populate `/src/` with core implementation
- [ ] Add `/tests/` suite
- [ ] Create `/config/` system
- [ ] Add multi-agent coordination
- [ ] Create IDE plugins (VS Code, Cursor)
- [ ] Build web dashboard for monitoring

## 📝 Contributing

This is an **active development project**. Contributions welcome!

See [RELEASE_NOTES_v0.8.9.md](../RELEASE_NOTES_v0.8.9.md) for latest changes.

---

**Need help?** Start with [INSTALL.md](../INSTALL.md) or [AI/README.md](../AI/README.md)
