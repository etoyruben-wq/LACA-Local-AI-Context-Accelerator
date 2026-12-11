# LACA Agent Bootstrap / Швидкий старт агента

Для AI-агента, який заходить у проєкт з папкою `AI`.

Важливо: `AI/`, `AI_OUT/` і `AI_STATE/` — це службові папки LACA. Вони не є основним проєктом, якщо користувач прямо не просив оновити LACA.

1. Прочитай `AI/ТЗ_UA.md` або `AI/TASK.md`.
2. Якщо ТЗ порожнє або тільки шаблонне — запитай користувача про точну задачу основного проєкту.
3. Виконай:

```bat
py AI\run.py continue
```

Потім прочитай:

```text
AI_OUT/context_state.vmem
AI_OUT/action_points.tsv
AI_OUT/context_report.md
AI_OUT/current_task.md
AI_OUT/attention_guide.md
AI_OUT/mistake_report.md
```

Після дії створити `RESULT.vmem` і виконати:

```bat
py AI\run.py result
```
