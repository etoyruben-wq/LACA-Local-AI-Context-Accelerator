# Propose → Validate → Commit

This protocol prevents an agent from treating planned text as an authorized project change.

## 1. Propose

Create a JSON object whose keys are project-relative paths and values are UTF-8 replacement text (`null` means delete):

```json
{
  "src/example.py": "print('new')\n",
  "obsolete.txt": null
}
```

```powershell
laca workspace --root . propose --changes proposal.json --actor agent-a --task-id T-1 --spec-id core --requirement REQ-001 --scope src --reason "implement accepted requirement"
```

Proposal creation writes no host project file. It captures base existence/hash, proposed hash, state version, task/spec/requirement links, reason, actor claim, and optional path scopes. Paths outside the project or under workspace state are rejected.

## 2. Validate

Run the relevant checks separately and record their results as a JSON array. Then validate:

```powershell
laca workspace --root . validate TX-... --checks checks.json --validator reviewer
```

Validation rechecks every base hash. Any failed check produces `VALIDATION_FAILED`. Validation does not authenticate a caller by itself and cannot increase authority. When protected multi-agent authority is required, use the existing operator-pinned coordination Policy Root and pass only a task/scope already granted there.

## 3. Commit

```powershell
laca workspace --root . commit TX-...
```

Commit requires a passing validation bound to the exact proposal hash, then rechecks base hashes again. A competing or external edit produces `stale_base` and nothing is committed.

LACA prepares replacement payloads and backups, fsyncs a journal, then uses `os.replace` for each replacement. Per-file replacement is atomic. A multi-file change is not a filesystem-wide atomic transaction; the durable journal provides deterministic roll-forward recovery.

## Recovery

An interruption leaves status `COMMITTING`, which appears as mandatory continuation context and in `NEXT.md`.

```powershell
laca workspace --root . recover TX-...
```

Recovery verifies already-applied targets, checks that unapplied targets still match their base, and rolls forward remaining entries. Divergence fails closed and preserves the journal/backups for review. `COMMITTING` is never reported as complete.

## External writes

LACA cannot prevent another process with equivalent OS permissions from changing files directly. `workspace observe` compares host snapshots, records such changes with actor `UNKNOWN` unless supplied by a trusted caller, and confirms a rename only when exactly one deleted and one added path share the same content hash.

