# LACA Event Maps

**Status:** first working implementation in LACA 1.0-dev. The event index is
populated by project checkpoint comparisons. Continuous filesystem watching,
incremental hash verification, and proven scan-time savings are not implemented.

## Purpose

LACA should resume project knowledge by navigating recorded changes, rather
than repeatedly rebuilding the whole project map for every small question.
The event map is a compact index of what changed and where its evidence lives;
it is not itself the authoritative project content or proof that a change is
correct.

## Benchmark target — not yet measured

LACA 1.0's product target is an **average reduction of at least 35% in total
LLM tokens per resumed task** versus the same agent workflow without LACA,
while preserving task correctness. For each task, calculate
`1 - (LACA total tokens / baseline total tokens)`, then report the arithmetic
mean across the task suite and the aggregate token-weighted result. Count both
input and output tokens, and also report context-recovery tokens separately.
Use the same repository snapshot, task, model, and acceptance checks in both
runs. Fresh one-off tasks should be reported separately from resumed work.

This is a target, not a result. The benchmark must be run and its data retained
before LACA claims 35% savings.

## Two separate maps

### Full file map — complete checkpoint inventory

The full file map answers **what existed at the latest full checkpoint**. It
contains all eligible project files, each addressed by a stable anchor and
path, with its observed content hash, size, and checkpoint generation. It is
the complete navigation surface for locating files; it is not loaded into an
agent prompt wholesale. It is a checkpoint baseline, not live proof that every
file remains unchanged after that checkpoint. The existing
`AI_STATE/project_map.json` and
knowledge checkpoint manifests already provide related data, but have
different jobs: the operational map supports project navigation, while a
checkpoint manifest is an integrity baseline. The design should reuse these
records or define a clear projection instead of silently maintaining duplicate
truths.

### Event map — what changed and when

The event map answers **what changes were observed, in what order, and where its evidence
lives**. It is a compact index of change events with pointers back to the full
file map and retained evidence. It does not replace the current inventory or
serve as proof that a change is correct.

## Time hierarchy

The primary small map is one **24-hour daily block**. Seven consecutive daily
blocks form a **weekly map**. A monthly map indexes the daily blocks within
that calendar month; a yearly map indexes the monthly maps in that year. Each
level stores summaries and references to its children, so the agent can descend
from year → month → day → event without loading every event at once. Weekly
maps provide a separate seven-day navigation view. A map at a higher level
must retain links to its lower-level records;
aggregation is not deletion or lossy compaction of canonical evidence.

The first implementation uses UTC boundaries for portable shared maps. Each
event has a monotonic SQLite sequence per event database; wall-clock labels
are for navigation. Daily, weekly, monthly, and yearly maps are indexed views
queried from the event table, not separate immutable aggregate files. Weekly
views use ISO weeks; months and years use UTC calendar boundaries.

**Deep scan is separate from event-map navigation.** It performs a full eligible
file-tree reconciliation and content-hash verification against the current
file map/checkpoint. It is explicit or scheduled, reports its scope and result,
and does not need to load full file contents into agent context. The event map
can tell the agent where to look quickly; deep scan checks the complete current
inventory. `state deep-scan` is the explicit command; `state verify` performs
the same full verification. In the current development build,
`state checkpoint` also performs a full file scan. Normal `AI/run.py continue`
does not create a full checkpoint on every run; it uses the incremental map
and schedules full-hash reconciliation weekly.

## Map navigation

### Daily map — hot window

The daily view prioritizes the current 24-hour block, and supports navigation
to yesterday and earlier blocks. It can also be bounded by the most recent N
events. These are navigation windows, not deletion or retention rules.

Each entry should contain only enough information to route retrieval:

- monotonically ordered database event sequence and observation time;
- event type, affected anchor/path, and actor or wrapped tool when known;
- before/after content hashes and the checkpoint generation used as a base;
- links to the full event, Ghost record, Scar, decision, or checkpoint.

`state events` queries this indexed view and returns references plus hashes,
not file contents. The resume packet includes a compact daily-map count and up
to five most recent file events when the context budget allows. Full
task-sensitive event retrieval is still future work.

### Weekly, monthly, and yearly maps — progressively wider views

Weekly/monthly/yearly views contain the ordered event index, stable anchors,
checkpoint references, and links to retained evidence at progressively wider
time ranges. They support navigation by time, anchor, path, event type, task,
agent, and checkpoint generation. Linear replay or full verification is an
explicit operation; routine resume must not load the entire history into the
agent context.

The full history retains the evidence needed to reconstruct state. Time maps
are rebuildable indexes over that history, not replacements for it.
Checkpoints and event records remain subject to the documented local trust
boundary.

## Three operational tiers

For implementation, the event map can expose these access tiers:

1. **Hot:** current daily map, optimized for resume.
2. **Warm:** weekly/monthly maps and frequently referenced project objects.
3. **Cold:** yearly maps, full event history, checkpoints, and exact Ghost
   payloads, loaded on demand.

Promotion and demotion affect access priority only. They must not silently
change canonical decisions, delete evidence, or turn a historical record into
current truth.

## Incremental detection and verification

- A first run establishes a full content-hash baseline.
- Filesystem notifications, Git status, wrapped tool actions, and agent events
  may identify likely changes and update the hot map incrementally.
- Modification time, file size, inode/file ID, and watcher notifications are
  hints for locating candidates. They are not proof of unchanged contents.
- Before a file change is accepted into a checkpoint or used as verified
  current context, LACA computes and compares its content hash.
- Watchers can miss events, and timestamps can be coarse or altered. LACA must
  perform a bounded reconciliation scan at startup or on schedule and provide
  an explicit full verification command. A dropped-event or stale-index
  condition must be visible in status.
- Network filesystems and unsupported platforms may require polling or a full
  scan fallback.

Point scanning cannot guarantee detection of every intermediate write if the
operating system drops notifications and the file changes back before
reconciliation. LACA should distinguish **current file-state verification**
from **complete capture of every transient event**.

## Ordering and multi-agent changes

The shared event stream needs a single atomic sequence allocator or an
equivalent conflict-safe ordering rule. Each agent-generated event should
include its agent identity, task/claim when applicable, base checkpoint
generation, and a unique event ID. Concurrent events remain separately
visible; an event must not silently overwrite another agent's decision.

Wall-clock labels such as today/yesterday are display/navigation filters, not
the primary ordering key. Sequence and causal references determine order;
timestamps are descriptive and may be affected by clock changes or timezone.

## Scars and materialized indexes

The Scar event chain remains the durable history. A compact current-state
index (for example, active Scar IDs by scope) can make common lookups fast and
can be rebuilt by replaying the chain. Appending a Scar should not parse every
historical event. Periodic full chain verification can remain linear in history
size and should be separate from ordinary append/resume operations.

Any derived index or hot map is disposable and rebuildable. Its generation,
source checkpoint, and last processed event sequence must be recorded so LACA
can detect lag and rebuild it safely.

## Measurements required before release

Compare full-scan resume with event-map resume on the same repositories and
tasks. Record at least:

- files and bytes read or hashed;
- time to resume and time to full verification;
- context tokens loaded;
- missed or stale change detections;
- task completion errors or repeated work.

Correctness gates: cold start, clean resume, one-file edit, rename, delete,
rapid edit/revert, watcher overflow, stale index, concurrent agent changes,
and full-history rebuild must all produce explicit and reviewable results.

## Current implementation boundary

`KnowledgeState.checkpoint()` compares the current full hashed file map with
the preceding checkpoint and appends add/modify/delete events to
`AI_STATE/knowledge/events.sqlite`. Routine `continue` also appends changes
detected by its metadata-triggered incremental scan. Events record whether
they came from `checkpoint` or `fast_scan`. Timestamps record observation
time, not exact edit time. Changes created and reverted between scans are not
represented. A fast scan can miss content edits that preserve both size and
mtime; full-hash reconciliation catches those cases.

`state events ROOT --period day|week|month|year` pages the indexed events.
`state files ROOT` pages the full current checkpoint file map, including
anchors and content hashes. `state deep-scan ROOT` runs complete current-tree
reconciliation. Map queries are indexed and do not read project file contents.

`KnowledgeState.delta()` and `verify()` rescan and hash eligible project files.
Normal `AI/run.py continue` performs an incremental map update and records
detected changes without a full checkpoint each time. It still walks and stats
eligible files, reusing hashes when size and mtime match. A full-hash checkpoint
reconciliation runs weekly; `state deep-scan` remains available on demand.
Resume is explicitly marked as not live-verified. Existing checkpoints remain
integrity baselines, not tamper-proof storage.
