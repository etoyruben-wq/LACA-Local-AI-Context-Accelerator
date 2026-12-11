# Продовження роботи з навичками й нотатками
З кореня проєкту з папкою AI:
```
python AI/run.py workspace focus --session-id new-chat --task-id release --step verify
python AI/run.py workspace skill-link ../shared/checksum.json
python AI/run.py workspace skill-bind checksum --version 1 --task-id release --step verify
python AI/run.py workspace note-add approval-A --text "Перевірено лише збірку A" --source reports/check.txt --origin operator --topic verified-build
python AI/run.py workspace note-add pending-B --text "Перевірити збірку B перед прийманням" --task-id release --step verify --origin operator
python AI/run.py workspace context --session-id new-chat
python AI/run.py workspace skill-show checksum --version 1
```
Скопіюйте examples/focus/checksum.json до спільної папки один раз; у кожному проєкті зареєструйте посилання. reports/check.txt має існувати. skill-show перевіряє SHA-256 перед читанням спільної інструкції. Новий текст потребує нової версії. Навичка є довідкою й не змінює права.
Без --task-id нотатка стосується всього проєкту; з ним — однієї задачі; --step додає точніший відбір. Команда focus лише з --session-id скидає вибір цього чату. Для повернення із реєстру: python AI/run.py project use NAME --session-id CHAT. Якщо пакет має наступну сторінку, дозавантажте її командою context з --page N.
Фокус окремий для кожної пари проєкт/чат. Після перезапуску передайте той самий session-id. Новий ID починає без задачі. Старий спільний фокус dev2 автоматично не успадковується. Старі журнали доставки збережено; новий формат починає нову історію.

workspace who показує задачу, крок, заявлені --path та час останнього focus/context. Це не блокування файлів. Через 5 хвилин без сигналу стан unknown; завдання зберігається. При перемиканні проєктів використовуйте project use NAME --session-id ID та project resolve --session-id ID. Інструкції навичок залишаються довідковими. Для явної перевірки дій skill-show підтримує --spec-id: metadata.required_actions звіряється з allowed_actions та denied_actions вимог погодженого ТЗ; заборона має пріоритет. Вільний текст не аналізується. Це не контроль shell або ОС.

skill-bind --mode recommend рекомендує навичку в заданому кроці; only обмежує видимість. Попередні прив’язки dev2 зберігають режим only. Для чітких нотаток у note-add є --build, --board, --check-kind, --topic та --supersedes ID. Заміна зберігає історію й вимагає збігу області. Це журнал тверджень, не механізм авторизації.
workspace propose --dependency PATH (можна повторювати) фіксує стан явно зазначених залежностей і перевіряє перед validate та commit. Зміна потребує нової пропозиції; не гарантує ізоляцію від зовнішнього запису під час commit.
