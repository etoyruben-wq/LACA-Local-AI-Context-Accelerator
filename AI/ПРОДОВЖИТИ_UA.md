# Інструкція «ПРОДОВЖИТИ» для AI-агента

1. Прочитай `AI/ТЗ_UA.md` або `AI/TASK.md`. Якщо це порожній шаблон, запитай точну задачу основного проєкту до редагування.
2. Виконай `py AI\run.py continue` для відновлення базового контексту.
3. Для workspace-задач звір `task_id`, прийняту spec revision, owner/lease, operation state і фактичні artifacts командою `py AI\run.py workspace continue --task-id ID --executor-state unknown`.
4. Не вважай тишу сесії доказом завершення executor. `session_id` не є credential.
5. Якщо задача вже завершена, прийми результат і зупинися. Не створюй наступну задачу без явного нового наміру.
6. Якщо effect невідомий, спочатку перевір файл/evidence/journal. Не повторюй операцію з можливим side effect.
7. Для `RECOVER_PARTIAL_COMMIT` використовуй лише `workspace recover` після успішної перевірки journal integrity.
8. `AI/`, `AI_OUT/` та `AI_STATE/` є службовими папками LACA, а не основним проєктом.
9. Повна процедура, рішення та межі: `AI/RECOVERY_DEV5_UA.md`.

