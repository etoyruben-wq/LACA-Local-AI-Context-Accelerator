# LACA 1.0.0.dev8 · Примусовий шар SSD (Strict State & Discipline)

SSD перетворює LACA з набору advisory-детекторів на замкнений цикл виконання з фізичною точкою примусу та детермінованим верифікатором (`0-float`, `0-LLM`, `0 зовнішніх бібліотек`).

## 1. Розміщення таблиць у наявних SQLite БД

Жодного зайвого файлу бази даних не створюється:
- `AI_STATE/coordination.sqlite`: `ssd_contracts`, `ssd_gates`, `ssd_verifier_runs`, `ssd_admin_audit`
- `AI_STATE/workspace/continuity.sqlite`: `ssd_reverts`
- `AI_STATE/economizer.sqlite`: `ssd_acceptance_loop` (семантичний стоп-кран за ключем `(contract_id, acceptance_idx)`, який неможливо скинути зміною прапорців `-O2 -> -O3`)
- `AI_STATE/workspace/ssd_staging_map.json`: зв'язок `contract_id <-> staging/contract-<id> <-> backups/contract-<id>`

## 2. Машина станів та розподіл прав

`PROPOSED -> LOCKED -> EXECUTING -> (PASS -> COMMITTED | FAIL -> REVERTING -> REVERTED -> BLOCKED)`

- **`ssd lock` / `ssd verify` / `ssd revert` / `ssd cancel` / `ssd deny`** — вимагають `LACA_COORD_ADMIN_TOKEN` (звіряється через `~/.config/laca/coord_admin_token.sha256` з правами `0600`). Агент фізично не може поставити собі `PASS`.
- **`economizer loop-reset` / `skill-set` / `tools-restore`** — закриті декоратором `@require_admin_token` з обов'язковим записом у `ssd_admin_audit` (при спробі виклику без токена повертають код `13` і `BLOCKED: admin token required`).
- **`ssd start`** — викликається агентом за одноразовим `lease_token`, виданим під час `LOCKED`. Агент працює тільки в `staging/contract-<id>/`.
- **`ssd verify`** — піднімає ізольоване overlay-дерево (чисті `CANON/` + `tests/` + файли зі `staging/contract-<id>/`), очищує змінні середовища від `LACA_COORD_ADMIN_TOKEN`, ганяє декларативні команди й предикати `acceptance[]`, і лише при 100% `PASS` атомарно переносить зміни у робочий `src/`. При `FAIL` автоматично виконує `revert` із перевірених за SHA-256 `backups/contract-<id>/`.

## 3. Windows 11 NTFS Enforcement (`scripts/setup_acl.ps1`)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_acl.ps1 -ProjectRoot . -CreateAgentUser
scripts\run_as_laca_agent.bat
```

`icacls` блокує для `LACA_Agent` будь-які операції `(W,D,DC)` у `CANON/`, `tests/`, `src/`, `AI/` та повний доступ до `backups/`, залишаючи право запису виключно у `staging/`.
