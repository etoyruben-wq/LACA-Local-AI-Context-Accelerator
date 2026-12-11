# LACA 1.0 Knowledge State

LACA 1.0 adds a local knowledge-state layer to the existing project map,
retrieval, evidence graph, and context optimizer.

## Commands

From the project root, use an installed package:

```sh
laca state checkpoint .
laca state delta .
laca state verify .
laca state events . --period day --offset 0 --limit 100
laca state files . --prefix src/ --limit 100
laca state deep-scan .
laca state restore . --task "the current task" --budget-tokens 800
laca state anchor . file:ANCHOR_ID
laca state export-vpack . --output AI_OUT/laca_vpack_projection.json
```

Exact cold context records are managed through the drop-in runner:

```sh
python AI/run.py ghost put --id decision-v1 decisions/current.md --type decision --provenance "approved project note"
python AI/run.py ghost list
python AI/run.py ghost verify decision-v1
python AI/run.py ghost wake decision-v1
python AI/run.py ghost wake decision-v1 --max-bytes 4096 --offset 4096
```

Negative experience is kept in a separate append-only Scar ledger:

```sh
python AI/run.py scar add --id S-1 --title "Wrong C++ standard" \
  --scope src/native --error "Build used C++11 and failed" \
  --correction "Use the declared C++20 standard" --evidence act:build-1
python AI/run.py scar list
python AI/run.py scar verify
python AI/run.py scar deprecate S-1 --reason "Build system migrated; old warning reviewed"
```

Scars are caution records, not automatic facts or prohibitions. They retain the
reported error, correction, scope, severity, and evidence references. Resume
context can surface recent active scars; agents must re-check their evidence
against the current project. A Scar is retired by appending a deprecation event,
never by editing the original event. The CLI records the caller's reason but
does not authenticate a human reviewer. `state verify` also checks the current
Scar ledger against the checkpoint anchor when one is present. Keep checkpoint
state and/or `--anchor` outside agent-writable storage for a stronger
tail-truncation check. Scar creation is explicit; failed tool
commands are not automatically classified as Scars. `scar verify` validates the event hash
chain against a sidecar `(event_count, head_hash)` anchor and, when present, the
latest checkpoint anchor. Put `--anchor` outside agent-writable storage for a
stronger tail-truncation check; a privileged process able to replace both the
ledger and all anchors can still evade local verification.

`put` freezes a UTF-8 file as an immutable, content-addressed record. `wake`
verifies and materializes the saved bytes only when requested. It reports both
payload and metadata integrity and whether the source file still matches. Wake
is capped at 64 KiB by default and supports byte offsets for paging; partial
responses report `next_offset`. A stale source
does not change the saved text, but the record remains `REFERENCE_ONLY` and
cannot silently become a current decision.

The local shared-session protocol is available through `AI/run.py`:

```sh
LACA_COORD_ADMIN_TOKEN=<operator-secret> python AI/run.py coord --policy-root /secure/path/laca-policy.json policy-init
LACA_AGENT_TOKEN=<lead-secret> python AI/run.py coord --policy-root /secure/path/laca-policy.json agent-add --agent lead
LACA_AGENT_TOKEN=<codex-secret> python AI/run.py coord --policy-root /secure/path/laca-policy.json agent-add --agent codex-a
LACA_AGENT_TOKEN=<lead-secret> python AI/run.py coord task-add --task-id T1 --title "Update parser" --assignee codex-a --agent lead --scopes src/parser
LACA_AGENT_TOKEN=<codex-secret> python AI/run.py coord --policy-root /secure/path/laca-policy.json task-claim --task-id T1 --agent codex-a --lease-seconds 300
LACA_AGENT_TOKEN=<codex-secret> python AI/run.py coord --policy-root /secure/path/laca-policy.json task-renew --task-id T1 --agent codex-a --lease-seconds 300
python AI/run.py coord list
```

The operator creates the Policy Root outside the shared project folder and
protects it from agent writes, for example:

```json
{"schema_version":1,"agents":{"lead":{"authority":2,"token_sha256":"<64-hex-sha256>"},"codex-a":{"authority":1,"token_sha256":"<64-hex-sha256>"}}}
```

Generate each agent token and the separate operator token from at least 16
cryptographically random bytes (128 bits); use 32 hex characters or more. The
Policy Root stores only each agent token's SHA-256. Deliver the raw credential
only through that agent's protected environment as `LACA_AGENT_TOKEN`; never
put it in the project or command line. `policy-init` pins the canonical path
and file hash into an append-only ledger history and requires the separate
`LACA_COORD_ADMIN_TOKEN`. The operator token's SHA-256 must already be stored
in `~/.config/laca/coord_admin_token.sha256`, protected from agent access (mode
`0600` on POSIX; an operator-only ACL on Windows). Setting the environment
variable alone does not authorize an admin action. A different caller-selected
file, changed content, or unpinned ledger fails closed; the constructor never
pins a policy implicitly.

For a new installation, the operator creates the admin hash file once, then
runs `policy-init`; agents must not have access to the admin secret or hash:

```sh
mkdir -p ~/.config/laca
python -c 'import getpass,hashlib; print(hashlib.sha256(getpass.getpass("Operator token: ").encode()).hexdigest())' > ~/.config/laca/coord_admin_token.sha256
chmod 600 ~/.config/laca/coord_admin_token.sha256
```
Policy changes require the operator-only `policy-update` command and the same
separate admin token, which must not be available to agent processes. Authority values are
not accepted from agents or trusted from the agents table. `task-add` requires
an authenticated creator at authority 1 or higher. A proposer cannot approve
their own decision. These controls still depend on OS permissions: an agent able
to edit the ledger database, trusted policy file, or another agent's secret can
bypass or undermine them.

Agents sharing this project folder use the same SQLite ledger. Path claims
block overlapping active tasks. Decision proposals remain noncanonical until
approved by a different agent with sufficient Policy Root authority. Divergent
proposals are surfaced for explicit resolution; changing an approved decision
requires naming the decision it supersedes. Each task records its base
checkpoint generation, and a claim is rejected if the shared checkpoint has
moved. Claims expire after their lease, can be renewed while active, and can be
reclaimed by another authorized agent after expiry. This protocol coordinates
claims; it does not enforce file permissions on the project.

The normal `python AI/run.py` startup continues the saved project map and
records metadata-triggered changes without hashing the full tree. Resume is
assembled from the checkpoint and event map without a full scan. Full-hash
reconciliation remains available through `state deep-scan` and runs weekly
after `continue`. `python AI/run.py boot` prints the resume packet without
scanning.

## State model

- **ANCHOR:** stable ID derived from a normalized project-relative path.
- **DELTA:** compares the current tree with the latest checkpoint.
- **VERIFY:** reports whether files match the checkpoint or state is stale.
- **GHOST:** inactive files remain addressable by anchor and are read on demand.
- **BUDGET:** startup context follows a configurable approximate token budget;
  the estimate is character-based and varies by model/tokenizer.
- **V-PACK bridge:** exports typed project objects, a `WORLD_BASE`, observed
  deltas, provenance, and Ghost handles into reviewable JSON.

## Event-map direction

The first version separates the **full checkpoint file map** (all eligible
files and hashes at the last checkpoint) from the **event map** (what changes
fast scans and checkpoints observed and when). Event navigation uses
24-hour daily blocks, seven-day weekly maps, then monthly and yearly maps.
Deep full-tree reconciliation remains a separate operation. These are
navigation/access levels, not rules for deleting history. Maps route an agent
to relevant anchors and evidence; they do not replace the evidence.

The time hierarchy is implemented: fast-scan and full-checkpoint observations
are recorded in `AI_STATE/knowledge/events.sqlite`, time-window queries expose
daily/weekly/monthly/yearly maps, and `state files` pages the full checkpoint
file map. Periods use UTC. `state deep-scan`, `state verify`, `state delta`,
and `state checkpoint` hash the full eligible tree. Resume is a navigation
operation and does not claim live verification. Fast `continue` still walks
and stats eligible files but reuses hashes when size and mtime match;
same-size/same-mtime edits may be missed until full reconciliation. Resume
context includes a compact daily-map summary and up to five recent observed
file events. See [`EVENT_MAPS.md`](EVENT_MAPS.md) for exact capture limits,
architecture, and gates.

Checkpoints are append-only JSON manifests under `AI_STATE/knowledge/`. They
contain paths, sizes, hashes, and stable anchors, not copies of project files.
The scanner excludes LACA state and tool folders, common dependency/build
folders, and common binary artifacts. Symlinks are not followed. The project
path is part of local project identity, so a moved checkout starts a separate
state history.

## V-PACK and Ghost boundary

LACA stores file identity and observed state; the V-PACK bridge exposes those
records as a structured, read-only projection. It is not ZIP compression and
does not claim to implement the V-PACK runtime codec or canonical Tree. The
projection labels itself `PROJECTION_ONLY`, sets `canonical_commit` to false,
and leaves symbol relations and dependencies marked `NOT_ANALYZED` until a
validated adapter supplies them. Export does not activate records or modify
project files.

Ghost records preserve exact UTF-8 bytes, a content hash, the source anchor,
checkpoint generation, and provenance. Payloads are stored by content hash and
loaded only on `wake`. This first adapter supports **EXACT** Ghost only;
approximate restoration is not implemented. Any future approximate profile
must declare its reconstruction method, error envelope, retained support, and
failure condition. Ghost is cold reference material, not the canonical active
state.

A checkpoint is an integrity baseline, not proof that a decision is correct.
The shared-session protocol does not launch agents, send messages, or connect
remote chats. All sessions must have access to the same local project directory.
The V-PACK bridge does not import a projection back into active project state;
round-trip validation and canonical propose → validate → commit are still open.

## Integrity, boundaries, and recovery status

Current 1.0 development support and future work are deliberately distinguished:

| Mechanism | Current LACA 1.0-dev behavior | Boundary / next step |
|---|---|---|
| **SCARS** | Explicitly entered append-only SQLite events, hash-chain verification against count/head anchors, deprecation events, recent warnings in resume, typed Scar handles in V-PACK projection. | Failed actions are not automatically classified. It does not learn or promote rules; caller-supplied deprecation reasons are not authenticated as human review. |
| **WORM / immutability** | LACA's Scar ledger rejects ordinary SQL `UPDATE`/`DELETE`; sidecar and checkpoint anchors detect tail truncation when retained; checkpoint history is append-only through the LACA API; file deletions appear in DELTA/VERIFY. | Application-level controls are not OS-enforced WORM storage. A privileged process can bypass triggers, replace/delete local databases or project files. Keep at least one anchor outside agent-writable storage to detect ledger replacement or tail truncation. |
| **Boundary / scope** | Multi-agent task claims reject overlapping declared path scopes; `env run` confines its working directory and declared file references to the selected project root. | The child process still inherits the host user's OS permissions. This is not a filesystem sandbox and cannot stop a command from opening undeclared absolute paths. OS-level isolation remains future work. |
| **Time travel / replay** | Checkpoints preserve manifests and DELTA describes current differences; exact Ghost records can restore individual frozen UTF-8 records. | A manifest is not a copy of project contents. Full-project historical restore and deterministic command replay are not implemented; they require retained content, ordered inputs, tool versions, and replay validation. |
| **Quarantine** | `env run` records an explicitly launched command and its declared file hashes. | No isolated execution or automatic staged commit is provided. A future quarantine needs a real OS sandbox or disposable worktree, verification gates, and explicit commit. |
| **Capabilities** | Protected Policy Root supplies authority ranks for decision approval; expiring path claims prevent concurrent declared task overlap. | Authority levels do not restrict OS, shell, network, or filesystem permissions. The Policy Root is only protected if OS permissions deny agents write access. |

The local hash chain is useful for traceability and detecting changed or
reordered retained events; it is not cryptographic proof against a privileged
local attacker and does not prove that no history was removed. Avoid calling
this release tamper-proof, deterministic replay, autonomous self-learning, or a
physical deletion lock.

## Environment and tool provenance

LACA captures an allowlisted snapshot of the host OS/distribution, architecture,
shell, active Python runtime, selected available tool versions, and requirements
declared in supported project configuration files. Host observations remain
separate from project-declared constraints. Normal `scan`, `continue`, and
`boot` refresh `AI_STATE/environment/latest.json` and write
`AI_OUT/environment_context.md`; resume context includes a compact reference.
The V-PACK projection may carry this observation as `ENVIRONMENT_PROFILE`.

Capture on demand:

```sh
python AI/run.py env capture
```

To associate a command with explicitly declared files, run it through the
provenance wrapper:

```sh
python AI/run.py env run --tool python --language python \
  --input src/task.py --output build/result.txt -- \
  python src/task.py
```

`AI_STATE/environment/tool_actions.jsonl` records the environment ID, command,
working directory, declared input/output hashes, exit code, and stdout/stderr
hashes and sizes. It does not store output contents. Sensitive-looking command
arguments are redacted; absolute command paths are replaced; probes do not
persist executable paths or environment-variable dumps. The next budgeted
resume packet includes up to five recent tool actions when they fit.

This is provenance for commands launched through `env run`; actions outside the
wrapper are not attributed. File attribution is limited to paths the caller
declares, and a detected host toolchain does not prove a target runtime,
successful build, or correct result. The probe matrix is allowlisted and can be
extended as supported toolchains are identified.
