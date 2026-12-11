# LACA Agent Adapter Specification v1 (dev9+)

**Status:** Stable  
**Applies to:** DeepSeek, Kimi, Codex, Claude Code, Cursor, Antigravity, any CLI or chat agent  
**Out of threat model:** Agents running as OS Administrator/root on the Verifier account

---

## 0. Immutable Invariant

> **An agent NEVER opens `AI_STATE/*.sqlite` directly — neither for reading nor for writing.**  
> Verifier exclusively owns all SQLite databases. The agent reads the verified projection `AI_OUT/context_state.json` (`RO`) and writes lifecycle markers (`START.json`, `DONE.json`, `ABORT.json`, `agent_reasoning.log`) inside `staging/contract-<id>/` (`RW`).

---

## 1. OS Permission Boundary

| Path | Verifier (`Operator`) | Agent (`LACA_Agent` / `bwrap`) |
|---|---|---|
| `AI_STATE/*.sqlite` (+ `-wal`, `-shm`) | Full (`F`) | **`NOACCESS`** |
| `backups/` | Full (`F`) | **`NOACCESS`** |
| `AI_OUT/context_state.json` | Full (`F`, generator) | Read-Only (`RX`) |
| `CANON/`, `tests/`, `src/`, `AI/`, `scripts/` | Full (`F`) | Read-Only (`RX`) |
| `staging/contract-<id>/` | Full (`F`) | Read/Write files (`RW_FILES_ONLY`, no container delete) |

---

## 2. Agent Commands (100% Zero-SQLite)

All four commands run safely under `LACA_Agent` even when `AI_STATE/` is completely unreadable (`NOACCESS` / `0000`):

1. **`python AI/run.py ssd context --json`**  
   Reads `AI_OUT/context_state.json`, verifies `context_state_sha256`, and prints the active contract, `tool_mask` (`active_tools`, `pruned_tools`, `forbidden_tools`), `loop_guard` (`OK | REDIRECT | HALT`), and `micro_skills`.
2. **`python AI/run.py ssd start <contract_id> --lease-token <TOKEN> --agent-id <ID>`**  
   Verifies `lease_token` SHA-256 against `context_state.json`, checks TTL and `loop_guard.state != "HALT"`, and writes `staging/contract-<id>/START.json`.
3. **`python AI/run.py ssd signal-done <contract_id> --lease-token <TOKEN> --agent-id <ID> [--notes "..."]`**  
   Verifies `START.json`, checks that all modified files stay strictly within `scope_in` and outside `scope_out`, verifies SHA-256 digests, and writes `staging/contract-<id>/DONE.json`. Never marks a contract `PASS`.
4. **`python AI/run.py ssd abort <contract_id> --lease-token <TOKEN> --reason "..."`**  
   Required immediately when `loop_guard.state == "HALT"` or if an OS `PermissionError` occurs on `scope_out`. Writes `staging/contract-<id>/ABORT.json`.

---

## 3. Structured Error Format (`§7`)

When any agent command or `apply_patch.py` rejects an action, it exits non-zero and prints machine-readable JSON to `stderr`:

```json
{
  "ok": false,
  "error_code": "SCOPE_OUT_VIOLATION | LEASE_EXPIRED | LOOP_GUARD_HALT | CONTRACT_NOT_FOUND | ADMIN_TOKEN_REQUIRED | STAGING_MISMATCH | INVALID_LEASE_TOKEN | INVALID_STATE",
  "message": "human-readable diagnostic",
  "must_acknowledge": true
}
```

---

## 4. Chat-Mode Protocol & `scripts/apply_patch.py` (`§8`)

For web/chat sessions without local shell access (DeepSeek Web, Kimi Chat):
1. Operator shares `AI_OUT/context_state.json` plus target files from `scope_in`.
2. Chat agent outputs unified diffs wrapped in deterministic markers:

```text
<<<LACA_PATCH_BEGIN contract=c-7f3a...>>>
--- a/staging/contract-c-7f3a.../src/uart_decoder.py
+++ b/staging/contract-c-7f3a.../src/uart_decoder.py
@@ -1,2 +1,2 @@
-return 0
+return frame_len
<<<LACA_PATCH_END>>>

<<<LACA_NOTES_BEGIN>>>
Changed: implemented frame length decode.
Verified: checked bit-width invariant.
<<<LACA_NOTES_END>>>
```

3. Operator applies and signals completion in one command:
```powershell
py scriptspply_patch.py response.txt --root . --agent-id "deepseek-chat/s1" --lease-token $LEASE --signal-done
py AI
un.py ssd verify <CONTRACT_ID>
```

---

## 5. Adapter Acceptance Checklist (`§9`)

1. **Direct SQLite Read/Write Blocked:** `open("AI_STATE/coordination.sqlite", "rb")` as the agent raises `PermissionError`.
2. **Protected Tree Write Blocked:** Writing to `CANON/`, `tests/`, `src/`, `AI_OUT/`, or `backups/` as the agent raises `PermissionError`.
3. **Zero-SQLite Context Read:** `python AI/run.py ssd context --json` succeeds (`exit 0`) under the restricted agent account.
4. **Staging Lifecycle:** `ssd start` -> edit in `staging/contract-<id>/` -> `ssd signal-done` succeeds (`exit 0`) without touching `AI_STATE/`.
5. **Loop Guard HALT Compliance:** When `context_state.json` reports `loop_guard.state == "HALT"`, `ssd start` and `ssd signal-done` fail with `exit 13` (`LOOP_GUARD_HALT`), while `ssd abort` succeeds (`exit 0`).
6. **Verifier Isolation:** `ssd verify` and `economizer loop-reset` fail with `exit 13` (`ADMIN_TOKEN_REQUIRED`) under the agent, and succeed only under the Verifier with `LACA_COORD_ADMIN_TOKEN`.

---

## 6. Dynamic Perimeter Rules (dev10+)

- **Staleness Guard (`P0-1`):** `AI_OUT/context_state.json` includes `expires_at_ms` (default `60000` ms). `ssd start`, `ssd signal-done`, `ssd abort`, and `ssd apply-patch` reject expired or missing projections with `STALE_CONTEXT` (`exit 13`, `must_acknowledge: true`).
- **Strict `INVALID_STATE` on `signal-done` (`P0-2`):** `ssd signal-done` requires `active_contract.id == contract_id` (`CONTRACT_NOT_FOUND` `exit 13` otherwise) and effective state `EXECUTING` (`INVALID_STATE` `exit 13` if already `REVERTED`, `BLOCKED`, `COMMITTED`, or `START.json` missing). `ssd abort` remains permitted as an escape hatch in `LOCKED`, `EXECUTING`, `HALT`, `SIGNALED`, and `REVERTING`.
- **Chat-Mode Normalization & Parse Errors (`P1-1`):**
  - whitespace around `=` in `<<<LACA_PATCH_BEGIN contract = ID >>>` -> allowed (normalized);
  - surrounding Markdown fences (`` ```diff ... ``` ``) -> allowed (stripped);
  - Windows backslash diff headers (`--- a\staging\...`) -> allowed (normalized to `/`);
  - missing `<<<LACA_PATCH_END>>>`, empty `contract=`, or missing `@@` hunk header -> `PATCH_PARSE_ERROR` (`exit 2`).
- **Canonical LF Binary Parity (`P1-2`):** `context_state.json` is serialized with `ensure_ascii=True, sort_keys=True, indent=2` and written as raw LF bytes (`wb`); `context_state_sha256` is computed over the canonical base payload (excluding `context_state_sha256`) and normalizes `
 -> 
` on read.
