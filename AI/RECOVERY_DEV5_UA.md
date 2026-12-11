# Відновлення та `continue` у LACA 1.0.0.dev5

Це інструкція для локального відновлення після втрати відповіді, завершення процесу або часткового файлового commit. Dev5 є кандидатом для перевірки, а не фінальним релізом.

## Канонічне значення `continue`

`continue` означає **відновити перервану вже прийняту роботу**. Завершена задача залишається завершеною. Якщо нової явної задачі немає, LACA показує прийнятий результат і зупиняється. Незалежна наступна задача потребує нового `task_id` і явного наміру.

LACA окремо зберігає:

- стан задачі: `ACTIVE` або `DONE`;
- стан операції: `CLAIMED`, `EXECUTING`, `RESULT_WRITTEN`, `CONFIRMED`;
- стан ефекту: `NOT_STARTED`, `OBSERVED` або невідомий за результатами point-check;
- видимість сесії: `VISIBLE` або `UNKNOWN`.

П'ять хвилин тиші не доводять, що executor завершився. `session_id` є лише міткою видимості й **не є credential**. Для записів executor потрібен випадковий lease token.

## Реєстрація наміру і lease

Спочатку revision має бути прийнята через `workspace spec-accept`; continuity перевіряє її immutable acceptance marker, а не довіряє номеру від caller.

```bat
py AI\run.py workspace continue-intent --task-id TASK-42 --spec-id core --spec-revision 3 --owner agent-a --operation-id OP-42 --target reports\result.json --session-id chat-a
```

Збережіть `lease_token` із відповіді. Перед виконанням:

```bat
py AI\run.py workspace continue-start --task-id TASK-42 --lease-token TOKEN
```

Після фактично спостереженого виконання:

```bat
py AI\run.py workspace continue-result --task-id TASK-42 --lease-token TOKEN --exit-code 0 --actual-command tool.exe --side-effect-count 1
```

Два процеси можуть одночасно подати наміри, але SQLite `BEGIN IMMEDIATE` приймає лише одну revision/operation для одного `task_id`. Обидва наміри залишаються в append-only таблиці разом із причиною відмови:

```bat
py AI\run.py workspace continuity-intents --task-id TASK-42
py AI\run.py workspace continuity-who
```

## Відновлення після втрати відповіді

Спочатку перевірте, чи executor ще живий, а потім передайте лише спостережений стан:

```bat
py AI\run.py workspace continue --task-id TASK-42 --session-id chat-new --executor-state alive
py AI\run.py workspace continue --task-id TASK-42 --session-id chat-new --executor-state not-alive
py AI\run.py workspace continue --task-id TASK-42 --session-id chat-new --executor-state unknown
```

Основні рішення:

| Рішення | Значення | Дія |
|---|---|---|
| `JOIN_ACTIVE_EXECUTOR` | executor підтверджено живий | чекати або приєднатися, не запускати копію |
| `ACCEPT_COMPLETED_NO_RERUN` | result та artifacts підтверджені або задача вже `DONE` | прийняти й зупинитися |
| `RESUME_INTERRUPTED` | усі declared files досі у стані `before`, ефект не почався | отримати recovery lease і виконати один раз |
| `VERIFY_EFFECT` | файл схожий на результат, але result record відсутній | перевірити evidence; повтор заборонений до перевірки |
| `RECOVER_PARTIAL_COMMIT` | частина файлів `before`, частина `expected` | перевірити journal і roll forward |
| `BLOCK_REPEAT_EFFECT_UNKNOWN` | effect не можна визначити | не повторювати; потрібна point-check/forensics |

Повторний `continue` не створює другий execution record, не збільшує side-effect count і не переписує artifact.

## Recipes, outputs і selective reverify

Перед запуском recipe зафіксуйте стан inputs/outputs:

```bat
py AI\run.py workspace verify-begin build-report --environment environment.json
```

Після запуску передайте `attempt_id`:

```bat
py AI\run.py workspace verify-record build-report --attempt-id ATTEMPT-ID --exit-code 0 --evidence reports\test.json
```

`record_verification` відрізняє `MISSING_BEFORE`, `VERIFIED`, `MODIFIED`, `DELETED` і `MISSING_AFTER_CLAIMED_SUCCESS`. Exit code 0 без promised output має статус `INCOMPLETE`, не `PASS`. Старі dev4 записи без output fingerprint та `REPORTED_RESULT` мають стан `UNKNOWN`.

```bat
py AI\run.py workspace verification-graph
py AI\run.py workspace status
```

Reverify поширюється лише declared ребрами output→input. Цикли обмежуються visited-set; незалежні recipes не позначаються stale. Відповідь містить causal chain та unverified gaps.

## Відновлення commit journal

```bat
py AI\run.py workspace recover TX-ID
```

Перед replay LACA перевіряє schema, transaction ID, кількість entries, target/stage/backup boundaries, hashes і `journal_sha256`. Неповний або пошкоджений журнал не дозволяє записувати project targets. Оригінальний `journal.json` зберігається byte-for-byte, а `recovery-blocked.json` фіксує hash і причину.

Commit є atomic лише для одного файла. Multi-file commit відновлюється roll-forward за журналом. Прямий зовнішній запис, який обходить LACA, неможливо заблокувати на рівні цієї бібліотеки; після нього потрібні `observe`, point-check та повторна валідація.

## Міграція dev4

Dev5 відкриває існуючий `AI_STATE/workspace` без руйнівної міграції. Старі verification records залишаються доступними, але output status буде `UNKNOWN` до нового observed run. Старий незавершений journal без integrity digest не є дозволом на replay. Збережіть forensic copy та створіть нову валідовану операцію після ручної перевірки.
