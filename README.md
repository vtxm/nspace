# nspace

Рабочее пространство инженера, который работает со множеством сессий ИИ-агентов. Сервис собирает и хранит
информацию (тикеты, PR, сборки, люди, команды, компоненты, сессии агентов), запускает расписания и плагины и
связывает фронтенды (VS Code, веб-страница, голос) с конкретными сессиями агента.

Python 3.11+, SQLite, одна зависимость ядра — `aiohttp`. Работает локально или в облаке.

- [Быстрый старт](#быстрый-старт)
- [Составляющие](#составляющие)
- [Подключение Claude Code](#подключение-claude-code) ← отсюда агент инструктирует пользователя
- [Доставка сообщений в сессию](#доставка-сообщений-в-сессию)
- [Конкурентный доступ к SQLite](#конкурентный-доступ-к-sqlite)
- [Версии схемы и database patches](#версии-схемы-и-database-patches)
- [События, задачи, расписания](#события-задачи-расписания)
- [Плагины](#плагины)
- [Работа с кодом: треды](#работа-с-кодом-треды)
- [Речевой сервис](#речевой-сервис)
- [Визуализация](#визуализация)
- [Навигация по коду](#навигация-по-коду)
- [IDE: окно и терминал](#ide-окно-и-терминал)
- [HTTP API](#http-api)
- [Устройство проекта и тесты](#устройство-проекта-и-тесты)

## Быстрый старт

```
pip install -e .                                  # или просто: pip install aiohttp
copy config.example.toml %APPDATA%\nspace\config.toml      # и поправьте (python -m nspace paths)
python -m nspace serve                            # http://127.0.0.1:8770/
python -m nspace install-claude                   # хуки, MCP-сервер и скиллы для Claude Code (user-level)
```

Страница `http://127.0.0.1:8770/` — простой фронтенд: сессии, тикеты, треды, задачи и расписания, плагины,
живая лента событий. Плагин для VS Code — в `vscode/` (см. его README).

### Где что лежит

Ничего не хранится в проектах. Всё — в стандартных папках пользователя (`nspace/paths.py`), `python -m nspace paths`
покажет точные пути:

| что | Windows | Linux | macOS |
|---|---|---|---|
| конфиг `config.toml` (токены) и свои плагины `plugins/` | `%APPDATA%\nspace` | `~/.config/nspace` | `~/Library/Application Support/nspace` |
| база `nspace.db`, файлы плагинов `files/`, переписка `threads/`, LSP-серверы `lsp/` | `%LOCALAPPDATA%\nspace` | `~/.local/share/nspace` | `~/Library/Application Support/nspace` |
| логи | `%LOCALAPPDATA%\nspace\Logs` | `~/.local/state/nspace/logs` | `~/Library/Logs/nspace` |
| кеш: индекс кода, рабочие папки LSP, состояние сканера транскриптов | `%LOCALAPPDATA%\nspace\Cache` | `~/.cache/nspace` | `~/Library/Caches/nspace` |

Конфиг: `--config`, иначе `$NSPACE_CONFIG`, иначе `config.toml` в папке конфига. Файлы из текущей папки не
читаются: сервис, запущенный из какого-то проекта, не подхватит его настройки. Кеш можно удалить в любой момент.
`[service] data_dir` (или `NSPACE_HOME`) собирает всё в одну папку. То, что раньше лежало в `~/.nspace`, переносится
при первом запуске само.

## Составляющие

| Часть | Что делает | Где |
|---|---|---|
| бэкенд (`mode = "full"`) | база, события, задачи, расписания, плагины, сессии агентов, треды, MCP-сервер, HTTP API | `nspace/` |
| локальный фоновый сервис (`mode = "collector"`) | тот же код без базы: плагины, которые должны собирать данные на машине пользователя (транскрипты Claude Code, CLI с локальной авторизацией), речь, локальные тулы. Данные пачками уходят в бэкенд (`/api/ingest`), остальные запросы проксируются туда же | `nspace/remote.py` |
| фронтенды | подменяемые: регистрируются сами (`POST /api/frontends/register`), слушают SSE, объявляют метаданные своих сообщений | `nspace/web/static/`, `vscode/` |
| речевой сервис | часть локального сервиса: STT/TTS на CPU, голосовые сообщения в сессию, тул `speak` | `nspace/speech/`, `nspace/plugins/speech.py` |

**Всё локально.** Один процесс `mode = "full"` на машине пользователя. Collector не нужен.

**Бэкенд в облаке.** В облаке — `mode = "full"` с `token`. На машине пользователя — `mode = "collector"` с
`backend_url` и тем же `token`. Агент, VS Code и хуки смотрят на локальный collector (`127.0.0.1:8770`): он
выполняет локальное (речь, `claude -p`, визуализатор) и проксирует остальное в бэкенд. Где собирать данные,
решает плагин: `[plugins.<имя>] where = "backend" | "collector" | "any"`.

## Подключение Claude Code

Нужно три вещи: работающий сервис, MCP-сервер `nspace` в конфиге Claude Code и хуки.

```
python -m nspace serve                      # оставить работать (или как задачу планировщика / службу)
python -m nspace install-claude             # для всех проектов: ~/.claude/settings.json, ~/.claude.json, ~/.claude/skills
python -m nspace install-claude --project E:\projects\myrepo   # или только для одного проекта
python -m nspace install-claude --dry-run   # показать, что будет записано
```

`install-claude` дописывает (с резервной копией `.bak`):
- MCP-сервер `{"type": "http", "url": "http://127.0.0.1:8770/mcp"}` (с заголовком `Authorization`, если задан токен);
- хуки `SessionStart`, `UserPromptSubmit`, `Stop`, `SessionEnd` → `python -m nspace.hook`;
- скиллы `nspace`, `nspace-voice`, `nspace-visualize`.

После этого **перезапустите сессии Claude Code**. Проверка: в новой сессии агент видит в контексте
«Your nspace session id: …», а `/mcp` показывает сервер `nspace`.

Если клиент умеет только stdio-MCP: `{"command": "python", "args": ["-m", "nspace", "mcp-stdio"]}`.

Если что-то не работает:
- `python -m nspace status` — сервис жив? (`connection refused` → запустите `serve`);
- нет тулов nspace → проверьте `~/.claude.json` / `.mcp.json` проекта, перезапустите сессию;
- агент не знает свой id → не сработал хук: `~/.claude/settings.json`, `hooks`; хук молча ничего не делает, если сервис
  недоступен (он никогда не ломает сессию);
- сессия не реагирует на сообщения, пока простаивает → пусть агент запустит `python -m nspace listen --session <id>`
  через Monitor, или включите `agent.pipe_fallback_seconds` (см. ниже).

Новая сессия из сервиса: тул `session_new` / `POST /api/agent/new` даёт ссылку `claude://code/new?q=…&folder=…`
(Claude Desktop) или `claude-cli://open?q=…&cwd=…` (CLI в терминале, `cli=true`). Фронтенды получают событие
`agent.open_url` и предлагают открыть.

История сессий берётся из транскриптов `~/.claude/projects/*/*.jsonl` (плагин `claude`, раз в 3 минуты, только
изменившиеся файлы): id, заголовок (своё имя > summary > первый промпт), папка, ветка, время, токены.
Ключ тикета в заголовке связывает сессию с тикетом.

## Доставка сообщений в сессию

Сервис различает сессии и адресует сообщение конкретной. Адрес — id, текущее имя, **любое прежнее имя**, префикс id
(6+ символов) или ключ тикета. На старте новой сессии известен только id. Когда сессия получает имя (`/rename`,
скилл, тул `session_rename`, заголовок из транскрипта), старые имена остаются адресами. Поэтому адрес продолжает
работать и после рестарта Claude Code.

Сообщение кладётся во входящие (`inbox`) и уходит первым из каналов, который его заберёт. Забор атомарный, дважды
сообщение не доставляется:

| канал | как | когда работает |
|---|---|---|
| `listen` | агент запускает `python -m nspace listen --session <id>` через **Monitor** (или фоновый Bash); каждое сообщение — строка, строка будит агента | живая сессия, в том числе простаивающая |
| `mcp` | сообщения приходят вместе с результатом любого тула nspace; `inbox_read(wait_seconds=…)` — long-poll | сессия, которая работает с nspace |
| `hook` | `UserPromptSubmit` добавляет их к промпту пользователя; `Stop` не даёт агенту остановиться, пока есть новые сообщения | любая сессия с хуками |
| `pipe` | `claude -p --resume <id>` с сообщением на stdin, в папке сессии; ответ — событие `agent.pipe.done` | **инициатор — сервис, а MCP недоступен** или сессия не запущена |

`pipe` включается явно (`channel = "pipe"` в `POST /api/agent/sessions/<адрес>/send`, `nspace send --channel pipe`)
или автоматически: `[agent] pipe_fallback_seconds = 120` — сообщение, которое никто не забрал за это время и для
которого нет живого `listen`, уходит через `claude -p --resume`. Команда выполняется на той машине, где живёт
сессия: бэкенд в облаке просит об этом collector событием `agent.pipe.request`.

Важно для `pipe`: Claude Code ищет сессии по папке проекта, поэтому сервис запускает `claude` в `cwd` сессии. Если та
же сессия открыта в UI, ход из `-p` допишется в её историю, но открытое окно увидит его только после
перезагрузки. Для открытых сессий лучше `listen`.

## Конкурентный доступ к SQLite

К базе одновременно обращаются HTTP-запросы, шина событий, задачи, расписания и плагины. Правила
(`nspace/db/__init__.py`):

- у каждого потока своё соединение (WAL, `busy_timeout`); общего соединения и глобальных локов нет;
- запись — одна короткая транзакция `BEGIN IMMEDIATE` (`Database.tx`), без сети и файлового IO внутри; ожидание
  чужой записи дольше `db.slow_write_ms` пишется в лог;
- асинхронный код не трогает SQLite в event loop: `aread` / `awrite` выполняют функцию в рабочем потоке;
- длинная работа режется на много коротких транзакций (импорт пачками по 50, чистка TTL кусками по 500);
- события пишутся пачкой: всё, что эмитнуто за несколько миллисекунд, — одна транзакция;
- медленное — асинхронная задача: запрос получает подтверждение инициации (202 + id), а выполнение подтверждается
  отдельно (`GET /api/jobs/<id>`, SSE-события `job.progress` по этапам и `job.done` / `job.failed`). Задачи одного
  «ряда» (`lane`) выполняются по очереди — это и есть линеаризация доступа к внешнему ресурсу.

## Версии схемы и database patches

Версия схемы лежит в таблице `schema_version` (история — `schema_history`). Патчи —
`nspace/db/patches/pNNNN_<имя>.py` с `VERSION`, `DESCRIPTION` и `apply(conn)`. `p0001_initial.py` создаёт все
таблицы и индексы первой версии. Пустая база имеет версию 0.

При старте (`nspace serve`, `nspace migrate`) применяются все патчи новее версии базы, каждый в своей транзакции,
по порядку. Поэтому новый сервис на старой базе всегда обновит схему и продолжит работу. База новее кода —
отказ запуска. Два процесса, стартующие одновременно, не применят патч дважды: версия перечитывается внутри
транзакции патча.

Новая версия схемы — новый файл `p0002_<что>.py` с `ALTER TABLE` / `CREATE INDEX` / переносом данных
относительно v1. Выпущенные патчи не правятся.

Плагинам менять схему нельзя. Для своих данных у них есть:
- **сущности** (`tickets`, `prs`, `builds`, `people`, `teams`, `components`, `sessions`) — известные поля в колонки,
  остальное в JSON `data`;
- **документы** `records` (`plugin, kind, key → JSON`, можно связать с сущностью);
- **свойства** `props` — дополнительное свойство любого объекта (`entity, id, plugin, name → value`);
- **файлы** `blobs` — объёмное (логи) лежит в папке данных пользователя, `files/<плагин>/`, в базе только описание.

У всего этого может быть TTL. Расписание `core.cleanup` (раз в час) удаляет просроченное кусками, файлы — после строк.
События, задачи и входящие живут `ttl.*_days`. Логи сервиса (`logs/`, info / warning / error) ротируются по дням,
старше `logs.keep_days` (30) удаляются.

## События, задачи, расписания

Всё работает на событиях (`nspace/core/bus.py`): `emit(topic, data)` сохраняет событие и раздаёт его подписчикам —
плагинам (`ctx.subscribe("job.*")`), SSE-клиентам (`/api/events?topics=…`, переподключение без потерь по
`Last-Event-ID`), доставке агенту. Обработчик, который упал или тормозит, не мешает ни источнику, ни другим
обработчикам; ошибка с полным traceback уходит в лог. Пример: пользователь нажал кнопку на фронте →
`POST /api/events {topic: "ui.…"}` → плагин отправил сообщение агенту (`agent.inbox`) и обновил статус в базе
(`entity.tickets.changed`) → страница перерисовалась.

Расписание (`nspace/core/scheduler.py`) только эмитит `schedule.<имя>`; работу делают подписчики. Форматы:
`every 15m`, `every 2h between 09:00-19:00`, `at 10:00,18:30`, суффикс `weekdays`. Время следующего запуска хранится
в базе: если запуск пропущен (сервис был выключен), он выполняется сразу после старта (`data.missed = true`). Итог
запуска (`ok` / `error` + полный текст ошибки) — в таблице `schedules`, на странице «Задачи» и в логе.

## Плагины

Плагин — модуль Python во встроенных `nspace/plugins/` или в `plugins.dirs` из конфига (по умолчанию
`plugins/` в папке конфига: ваши плагины и плагины агента). Контракт — в docstring `nspace/plugin.py`:

```python
NAME = "myplugin"
MODES = ("full", "collector")
DEFAULTS = {"interval": "every 15m"}

def setup(ctx):
    @ctx.schedule("poll", ctx.config["interval"])      # сбор по расписанию
    async def poll(ev):
        rc, out, err = await ctx.run(["gh", "pr", "list", "--json", "number,title"])
        await ctx.store.put_record("prs", "mine", out, ttl=86400)
        await ctx.emit("myplugin.polled", {})            # генерирует события

    @ctx.subscribe("ui.myplugin.refresh")               # подписан на события
    async def refresh(ev): ...

    @ctx.tool("myplugin_status", "…", {"x": {"type": "string"}})   # новый MCP-тул
    async def status(args, call): ...

    @ctx.job("myplugin.heavy")                          # асинхронная задача с этапами
    async def heavy(job):
        await job.stage("downloaded")
        return {...}

    @ctx.route("GET", "summary")                        # /api/p/myplugin/summary
    async def summary(req): ...
```

Плагину не обязательно что-то собирать: он может только реагировать — на события, задачи и вызовы агента.
Например, перезапуск сборки в Jenkins по кнопке на фронте или по просьбе агента:

```python
NAME = "jenkins_actions"
DEFAULTS = {"url": "", "user": "", "token": ""}        # [plugins.jenkins_actions] в конфиге

def setup(ctx):
    @ctx.job("jenkins.rebuild", lane="jenkins")         # POST /api/jobs {kind, params} → 202; этапы — события job.progress
    async def rebuild(job):
        http = await ctx.http()
        url, auth = ctx.config["url"], aiohttp.BasicAuth(ctx.config["user"], ctx.config["token"])
        async with http.post(f"{url}/job/{job.params['job']}/buildWithParameters", auth=auth, params=job.params.get("args", {})) as r:
            r.raise_for_status()
            queue = r.headers["Location"]
        await job.stage("queued", {"queue": queue})
        ...                                             # дождаться номера сборки, скачать лог в ctx.store.put_blob(...)
        return {"build": number, "status": result}

    @ctx.subscribe("ui.jenkins.rebuild")                # кнопка во фронтенде: POST /api/events {topic, data}
    async def on_click(ev):
        await ctx.service.jobs.submit("jenkins.rebuild", ev["data"], owner=ev["source"])

    @ctx.tool("jenkins_rebuild", "Rebuild a Jenkins job", {"job": {"type": "string"}, "args": {"type": "object"}}, required=["job"])
    async def tool(args, call):                         # агенту: сразу id задачи, итог — job_status / событие job.done
        return await ctx.service.jobs.submit("jenkins.rebuild", args, owner=call.session_id or "agent")
```

Задачи одного `lane` идут по очереди (к одному Jenkins — не больше одного действия разом), разные — параллельно.

Встроенные: `core` (чистка, базовые MCP-тулы), `claude` (сессии из транскриптов, канал `pipe`), `visualizer`,
`speech`, `code` (навигация по коду) и языковые `lang_java`, `lang_kotlin`. Плагины сбора данных (GitHub, Jira, Confluence, TeamCity, Jenkins) пока не написаны: инфраструктура
для них готова (расписания, `ctx.run` для `gh` / `tc`, `ctx.http()`, хранение в файлах с TTL для логов), токены —
в `[plugins.<имя>]` конфига. Пример того, что они должны собирать, — `cdb-ru.md`.

Агент расширяет систему сам: `plugin_scaffold(name)` → правка файла → `plugin_reload(name)`. Ошибки загрузки видны
в `plugins_list` и на странице «Система».

## Работа с кодом: треды

Для фронтенда обсуждение — это много тредов, привязанных к местам в коде. Для агента всё происходит в одной сессии
(`nspace/threads.py`):

1. Фронтенд копит сообщения в разных тредах и отправляет пачку: `POST /api/batches {session, items: [{thread_id, anchor, text, meta}], meta}`.
2. Агент получает одно структурированное сообщение: по каждому треду — файл, строки, символ, код, история треда и
   новый вопрос, плюс метаданные фронтенда.
3. Агент отвечает по каждому треду тулом `reply_threads(batch_id, replies=[{thread_id, text}])`. Фронтенд получает
   `thread.reply` по каждому и `batch.answered`, когда отвечены все.

Протокол переносит произвольные метаданные: фронтенд объявляет их схему при регистрации (`meta_schema`) и кладёт в
`meta` сообщений и пачек, сервис передаёт их агенту как есть.

Переписка хранится файлами, как транскрипты Claude Code: `<данные>/threads/<репозиторий>/<ветка>/<тред>.jsonl`.
Первая строка описывает тред (координаты кода, ревизия, сессия), дальше строки только дописываются: сообщения,
смена статуса, новые координаты после правок. Репозиторий определяется по общему git-каталогу, поэтому все ворктри
одной ветки видят одни и те же треды, а треды других веток не видны. Пачки и их статус — в `threads/batches.jsonl`.
`[ttl] threads_days` удаляет треды, которых давно не трогали (0 — хранить всегда).

## Речевой сервис

Часть локального сервиса (`[speech] enabled = true` на машине с микрофоном):

- **STT** — `faster-whisper` (модель `small`, int8 на CPU, хорош для русского, английского и смеси) или `vosk`, или
  свой класс `module:Class`.
- **TTS** — Silero (`v4_ru`, `v3_en`; torch на CPU, быстро) или системные голоса (`system`), или свой класс; движок
  выбирается по языку текста. Для моделей без латиницы (русский Silero) английские слова и цифры транслитерируются
  (`nspace/speech/translit.py` с `it-lexicon.txt`, скопированы из exec-visualizer; CMUdict — если установлен).
- Голосовое сообщение уходит выбранной сессии с контекстом — куда смотрит пользователь (файл, строка, класс и метод,
  выделенный текст, слово под курсором, видимые строки) — и с промптом: отвечать кратко, простым текстом без
  форматирования, через тул `speak`, потому что пользователь слушает ответ через TTS.
- MCP-тулы: `speak(text, lang?)`, `speech_stop`. HTTP: `/api/p/speech/listen/start|stop|cancel`, `/say`, `/stop`,
  `/transcribe`, `/status`. События: `speech.listening`, `speech.recorded`, `speech.cancelled`, `speech.transcribed`,
  `speech.speaking`, `speech.done`.

Установка (torch предполагается уже установленным; если его нет, ставится CPU-сборка):

```
scripts\setup_speech.bat            # Windows
scripts/setup_speech.sh             # macOS / Linux (нужен PortAudio)
python scripts/setup_speech.py --check
```

## Визуализация

Плагин `visualizer` объявляет MCP-тулы для плеера сценариев — он входит в nspace (`nspace/visualizer`), настраивать ничего не нужно (`[plugins.visualizer] viewer` — только чтобы взять другую его копию):
`viz_dsl`, `viz_validate`, `viz_add` (сохранение и озвучка — задача), `viz_list`, `viz_open` (событие `viz.open`:
VS Code открывает плеер во вкладке рядом с редактором, шаги подсвечивают код), `viz_export_svg`. Файлы плеера
доступны по `/api/p/visualizer/viewer/…`. Порядок работы для агента — скилл `nspace-visualize`.

## Навигация по коду

Сервис умеет навигацию и поиск по коду, как в IDEA (подмножество; логика символов перенесена из vimconf), и отдаёт
это фронтендам через API (`/api/code/*`), а агентам — через MCP-тул `code_query`. Работает там, где лежит код:
в локальном сервисе (full или collector).

```
python scripts/setup.py                # всё, чего на машине нет (пакеты, ripgrep, JDK, серверы, TLA+); есть всё — без сети.
                                       # nspace-ide.cmd / nspace-tui.cmd и сама IDE при старте запускают его сами
pip install -e .[code]                 # tree-sitter (Java, Kotlin); watchfiles — в основных зависимостях
python scripts/setup_lsp.py            # JDK 25 (если системная Java < 21), Eclipse JDT LS, JetBrains Kotlin LSP, TLA+ (грамматика, tla2tools.jar)
python scripts/setup_lsp.py --check    # что найдено (серверы vimconf тоже подхватываются)
python scripts/setup_lsp.py --only tla # только TLA+: SANY проверяет спеку при сохранении, TLC — панель TLC (Analysis → TLA+: Model-Check with TLC)
```

**Проект — любая папка.** Папка без git (или та, которой git не доверяет, например диск другого пользователя
Windows) индексируется прямо с диска: обход без `build/`, `target/`, `node_modules/`, `.gradle/`, `.idea/` и т.п.,
файлы перечитываются только при смене размера или времени изменения, новые и изменённые файлы видит `watchfiles`.
Git-репозиторий получает больше: базовый снимок `main`/`master` и **дельту каждой ворктри** к нему, один индекс на
репозиторий. Все ворктри открываются в одном окне и переключаются без новой индексации. Файл, открытый «на лету»
вне проектов, проектом не становится.

**Откуда ответ.** Каждый запрос идёт по цепочке: языковой сервер → общий индекс → ripgrep (или `git grep`), и
ответ говорит, откуда он (`source`). Пока LSP-сервер стартует или импортирует проект, отвечает индекс; пока индекс
строится, текстовый поиск и поиск файлов идут через rg по файлам на диске.

| `kind` | что | LSP | индекс |
|---|---|---|---|
| `text` | подстрока (`case_sensitive`) | — | триграммный FTS5; rg, пока индекс неполон |
| `files` | имя файла | — | пути ворктри |
| `classes` | тип по имени, потом файл | — | символы |
| `symbols` | любое объявление по имени | — | символы |
| `definition` | объявление символа под курсором | definition | одноимённые объявления, ближние первыми |
| `implementation` | реализации, переопределения | implementation | наследники по объявленным базам |
| `usages` | использования, сгруппированные по категориям → файлам → содержащим символам | references + категории из индекса | слово целиком + категории |
| `hierarchy`, `parent` | предки и потомки; для метода — переопределённый | type hierarchy | объявленные базы и сигнатуры |
| `structure`, `previous`, `next` | структура файла, соседнее объявление | document symbols | символы файла |
| `calls` | входящие и исходящие вызовы | call hierarchy | — |

Позиции: `line` с 1, `col` с 1 в единицах UTF-16 (как LSP и VS Code). Категории использований: Declaration, Calls,
Writes, Reads and other references, Type references, Imports and packages, Comments.

**Языки — плагины.** `lang_java` (tree-sitter + Eclipse JDT LS) и `lang_kotlin` (tree-sitter + JetBrains Kotlin
LSP) регистрируют `LanguageSpec` (`nspace/code/languages.py`): расширения, грамматику tree-sitter, способ запустить
сервер. Новый язык — такой же плагин. Без сервера язык всё равно получает индекс и rg. Серверы запускаются по
требованию, по одному на (язык, ворктри), не больше `lsp_max_per_language` одновременно (JVM-серверы тяжёлые:
вместе около 2 ГиБ на небольшом проекте), и останавливаются после `lsp_idle_minutes` простоя.
`lsp_worktrees = "main"` оставляет серверы только основному чекауту. Несохранённый текст редактора
(`/api/code/overlay`) уходит серверу как `didOpen`/`didChange` перед запросом. Изменения файлов, найденные
синхронизацией, уходят ему как `didChangeWatchedFiles`.

**Общий индекс между ворктри** (`nspace/code/index.py`, своя SQLite на репозиторий, со своими database patches).
Индекс — кеш: он лежит не в проекте, а в папке кешей пользователя, как у IDE (у IntelliJ это
`%LOCALAPPDATA%\JetBrains\…\caches` / `~/.cache/JetBrains`): `%LOCALAPPDATA%\nspace\Cache\code` в Windows,
`~/Library/Caches/nspace/code` в macOS, `~/.cache/nspace/code` в Linux (`[code] index_dir` переопределяет). Там же
рабочие каталоги LSP-серверов. Удалить папку можно в любой момент: всё пересоберётся. Размер — примерно 1,3 объёма
исходников: копия текста (для поиска строк) плюс триграммный FTS5 без позиций (`detail=none`, в 8 раз меньше
полного при тех же результатах).
- индекс адресуется содержимым: текст и символы хранятся по git blob id файла, поэтому одинаковые файлы всех ворктри
  индексируются один раз;
- бейзлайн — снимок ветки `main`/`master` (или `origin/HEAD`, или `[code] baseline`): путь → blob из `git ls-tree`, без
  чтения файлов;
- дельта ворктри — файлы, отличающиеся от бейзлайна: коммиты её ветки (`git diff-tree <base> HEAD`) плюс
  незакоммиченные и неотслеживаемые файлы (`git status`, содержимое хешируется сервисом). Ворктри на старом коммите
  получает большую дельту, остальные это не затрагивает;
- инвалидация точная: содержимое под blob id не меняется, меняется только отображение путь → blob. Правка файла
  заменяет одну строку дельты. Когда `main` уходит вперёд, новый снимок строится из старого и `git diff-tree`,
  переключается одной транзакцией, а дельты всех ворктри пересчитываются;
- открытие одной ворктри регистрирует все ворктри репозитория (`all_worktrees`). Удалённые ворктри теряют дельту, а
  blob'ы, на которые никто не ссылается, удаляются (расписание `code.gc`, раз в час).

**Как узнаются изменения.** Фронтенд сообщает о сохранении (`/api/code/changed`) — синхронизируются только эти
файлы. С `watchfiles` сервис сам видит изменения файлов и git-каталога (коммит, checkout, движение `main`). Без него
работает опрос раз в `poll_seconds` (60 с); с ним опрос — редкая страховка раз в `poll_seconds_watched` (5 мин). `watchfiles`
входит в обязательные зависимости. Опрос всегда ждёт не меньше пятикратного времени предыдущего круга, чтобы
медленный `git status` на большом репозитории не грузил машину.

API для фронтендов:

| | |
|---|---|
| `POST /api/code/workspaces {path}` → 202 | начать индексацию ворктри (и остальных ворктри репозитория) |
| `GET /api/code/status[?workspace=]` | ворктри: файлы, `pending`, `ready`, размер дельты, ветка; запущенные LSP-серверы; языки |
| `POST /api/code/query {kind, workspace \| file, line, col, query, case_sensitive, limit, group}` | запрос (также `GET` с теми же параметрами) → `{rows, groups?, source, ready, pending, limited, ms}` |
| `POST /api/code/overlay {file, text \| null}` | несохранённый текст буфера (null — убрать) |
| `POST /api/code/changed {files \| workspace}` | файлы сохранены / ворктри изменилась |
| `DELETE /api/code/workspaces {path}`, `POST /api/code/gc` | |

Строка результата: `path` (относительно ворктри; вне её — абсолютный, `external: true`), `abs_path`, `line`, `col`,
`text`, и по виду запроса — `name`, `kind`, `qualified`, `container`, `category`, `direction` (Parents / Children /
Incoming / Outgoing), `depth`, `begin`/`end`. События: `code.workspace.opened`, `code.worktree.synced`,
`code.baseline.changed`, `code.index.progress` / `code.index.idle`, `code.lsp.status`.

## IDE: окно и терминал

`nspace ide` — собственный фронтенд: проекты, дерево, вкладки, навигация и поиск как в IDEA, git, дифф, визуализатор.
Тяжёлую работу (LSP, индекс) делает сервис nspace; IDE с ним только разговаривает.

```
pip install -e .[ide]                       # pywebview (окно) и textual (терминал)
nspace ide E:\projects\nspace E:\notes\todo.md   # папки — проекты, файлы — вкладки
nspace ide --tui E:\projects\nspace          # то же в терминале (Windows Terminal, SSH)
```

### Запуск с панели задач

```
pip install -e .[ide]
nspace ide --install-shortcut          # + --desktop, чтобы и на рабочий стол; --remove-shortcut убирает
```

Windows: в меню «Пуск» появляется **nspace IDE** со своим значком. Найдите его в «Пуске» → правый клик →
**Закрепить на панели задач** (Windows не даёт программам закрепляться самим). Ярлык запускает
`pythonw -m nspace.ide` — без консольного окна; у ярлыка и окна общий AppUserModelID, поэтому закреплённый значок
и открытое окно — одна кнопка на панели. Повторный клик, когда IDE уже открыта, выводит её окно вперёд. Ошибки
старта — в `<логи>/ide.log` и в окне-сообщении. Linux: `~/.local/share/applications/nspace-ide.desktop`.
Тот же запуск без ярлыка: `nspace-ide` (ставится вместе с пакетом) или `pythonw -m nspace.ide`.
Терминальная IDE: `nspace` без аргументов в терминале, `nspace-tui [папки]` (и `nspace-tui.cmd` в корне репозитория)
или `nspace ide --tui`.

### Меню и открытие папок

Сверху — главное меню: File, Edit, View, Navigate, Git, Tools, Help (мышью или Alt+буква, дальше стрелки,
Enter, Esc); у каждого пункта видна его клавиша. **File → Open Folder…** (Ctrl+Shift+O) и **Open File…**
(Ctrl+O) открывают системный диалог Windows; в окне браузера (без pywebview) — свой: путь с дополнением по
мере набора, диски и домашняя папка, недавние проекты; Enter — войти в папку, Ctrl+Enter — открыть её,
Backspace — на уровень выше. **Open Recent** — ранее открытые проекты (их же показывает пустое окно).
View: масштаб (Ctrl+= / Ctrl+- / Ctrl+0, запоминается), полный экран (F11), схема цветов.

- **Одно ядро, два вида.** Логика (`nspace/ide/core.py`) общая: проекты, вкладки, история переходов, недавние
  файлы, дерево проекта и режим коммита, git, запросы навигации, команды агента. Окно (`nspace/ide/web`, CodeMirror 6)
  и терминал (`nspace/ide/tui.py`, Textual) только рисуют.
- **Окно** — системный webview через pywebview (WebView2 в Windows); без него — Edge или Chrome в режиме приложения
  со своим профилем. Экземпляр один: повторный `nspace ide <путь>` открывает путь в уже открытом окне.
- **Скорость старта проверяется тестами** (`tests/test_ide.py`, три проекта по 30 тысяч файлов): ядро восстанавливает
  сессию за ~1 мс, процесс готов за ~150 мс, окно с редактором и деревом — за ~150–250 мс, терминал — за ~170 мс,
  передача пути в запущенную IDE — ~70 мс. На старте ничего не сканируется: дерево читает папку, когда её раскрывают;
  у восстановленных вкладок читается только активная; сервис подключается в фоне (и запускается сам, если не
  отвечает).
- **Несколько проектов в одном окне.** У каждого свои вкладки: при переключении (Alt+Shift+P, Ctrl+Alt+] / [) видны
  вкладки этого проекта и его последний файл. Отдельные файлы вне проектов видны всегда.
- **Данные** — в папке пользователя (`<данные>/ide/`): `state.json` (проекты, вкладки, недавние файлы). Папка
  конкретного проекта `ide/projects/<имя>-<хеш>/` создаётся, только когда ему есть что сохранить.
- **Агент управляет редактором** через те же тулы `editor_*` / `editor_show`: IDE регистрируется в сервисе как
  фронтенд и прокручивает, выделяет и подсвечивает код с заметкой.
- **Визуализатор** (Ctrl+Shift+V) открывается справа; шаги сценария открывают и подсвечивают код в редакторе.
- **Автосохранение**, как в IDEA: файл открытого проекта, который есть на диске, сохраняется через секунду после
  последней правки, при переходе на другую вкладку, при уходе из окна и при закрытии; вопроса «сохранить?» нет.
  Файлы вне проектов и новые файлы сохраняются по Ctrl+S. Если файл тем временем изменила другая программа,
  автосохранение его не перезаписывает: в строке состояния — предупреждение, Ctrl+S спросит.
- **Схемы цветов**: darcula (по умолчанию), dark-plus, monokai, nord, light — Ctrl+Shift+A → Color Scheme.
- **LSP при наборе.** Автодополнение (само при наборе и после `.`, Ctrl+Space — явно; с документацией и
  импортами, которые сервер добавляет сам), документация по наведению и по Ctrl+Q, ошибки и предупреждения
  подчёркиваются, на полях — значок, в строке состояния — счётчик, F2 — к следующей. Несохранённый текст уходит
  в сервис через 0,4 с после последней правки, так что ошибки следуют за набором. Пока языковой сервер стартует
  (или его нет), дополнение берёт имена из индекса и слова файла, документация — строку объявления.

### Голос в IDE

Без удержания клавиши: **Ctrl+Alt+Space** включает микрофон (в терминале ещё Alt+T), в строке состояния —
красный `● REC 0:07 → сессия`; работать в редакторе можно дальше. **Повторное нажатие** останавливает запись
и отправляет сказанное агенту вместе с тем, куда вы смотрите в этот момент: файл, строка, слово под курсором,
выделение, метод и класс вокруг курсора, видимые строки. **Esc** отменяет запись, ничего не отправляя. Клик по
значку микрофона внизу — то же, что Ctrl+Alt+Space.

- Микрофон живёт, только пока открыта IDE: закрытие окна отменяет запись. Начало записи обрывает речь агента.
- Сессия: выбранная для проекта (**Alt+Shift+A**, запоминается по проекту), иначе последняя сессия Claude Code,
  запущенная в папке проекта. Если таких нет — откроется выбор.
- Ответ агент даёт тулом `speak` (через TTS) и может по ходу прокрутить и подсветить код через `editor_show`.
- Нужен речевой сервис (`[speech] enabled = true`, `scripts/setup_speech`), иначе IDE скажет, чего не хватает.

Клавиши — как в IDEA, по физическим клавишам (работают и в русской раскладке). В терминале у каждого действия есть
запасная функциональная клавиша (терминал не передаёт Ctrl+Shift+буква, Ctrl+H, Ctrl+Tab), как в vimconf:

| Действие | Окно | Терминал |
|---|---|---|
| Все действия с их клавишами | Ctrl+Shift+A | F1 |
| Класс / файл / символ | Ctrl+N / Ctrl+Shift+N / Ctrl+Alt+Shift+N | Ctrl+N / Alt+N / Alt+S |
| Поиск в файлах (с предпросмотром, Alt+C — регистр) | Ctrl+Shift+F | F2 |
| Недавние файлы; переключатель | Ctrl+E; Ctrl+Tab (держать Ctrl) | Ctrl+E |
| Объявление; реализации; родитель | Ctrl+B, Ctrl+клик; Ctrl+Alt+B; Ctrl+U | Ctrl+B; Ctrl+Alt+B; Ctrl+U |
| Иерархия типов; вызовов | Ctrl+H; Ctrl+Alt+Shift+H | Alt+F2; Ctrl+Alt+H |
| Использования (по категориям, файлам, символам) | Alt+F7 | F3 |
| Структура файла | Ctrl+F12 | F5 |
| Предыдущий / следующий метод | Alt+↑ / Alt+↓ | F9 / F10 |
| Назад / вперёд по истории переходов | Alt+← / Alt+→ | Alt+← / Alt+→ |
| Перейти к строке | Ctrl+G | Ctrl+G |
| Показать файл в дереве | Alt+F1 | F8 |
| Дерево проекта / режим коммита | Alt+1 / Ctrl+K | F11 / F12 |
| История git (поиск по сообщению, автору, e-mail, хешу) | Ctrl+Alt+H | Alt+H |
| Дифф: следующее / предыдущее изменение; к исходнику | F7 / F6; F4 | F7 / F6; F4 |
| Сохранить; закрыть вкладку | Ctrl+S; Ctrl+F4 | Ctrl+S; Ctrl+F4 |
| Дублировать / удалить строку; комментарий | Ctrl+D / Ctrl+Y; Ctrl+/ | Ctrl+D / Ctrl+Y |
| Дополнение; документация; следующая ошибка | Ctrl+Space; Ctrl+Q; F2 | — |
| Голос: начать / отправить; отменить; выбрать сессию | Ctrl+Alt+Space; Esc; Alt+Shift+A | Ctrl+Alt+Space, Alt+T; Esc; Alt+Shift+A |

В дереве: ←/→ сворачивают и разворачивают узел (или переходят к родителю / первому потомку), Enter открывает,
Tab возвращает в редактор. В режиме коммита: пробел — добавить в индекс / убрать, Enter — дифф, сообщение и Commit
(Ctrl+Enter); в терминале `c` — коммит. Цвета: неотслеживаемые красные, новые зелёные, изменённые голубые.

Пока нет: треды-комментарии к коду прямо в IDE (сервис и протокол готовы, в окне есть метки на полях, но нет
интерфейса), привязка кликов по визуализации к коду, дополнение и подсказки в терминальном режиме (там есть
счётчик ошибок). Сборка редактора: `cd nspace/ide/web && npm install && npm run build` (результат `dist/` в
репозитории, Node.js пользователю не нужен).

## HTTP API

| | |
|---|---|
| `GET /api/health`, `/api/status` | состояние, версия схемы, плагины, расписания |
| `GET /api/events?topics=a.*,b&session=` | SSE (`Last-Event-ID` для продолжения); `POST /api/events {topic, data}` |
| `POST /api/jobs {kind, params, dedupe}` → 202 | `GET /api/jobs/<id>`, `/api/job-kinds`, `POST /api/jobs/<id>/cancel` |
| `GET /api/schedules`, `POST /api/schedules/<name>/run` | |
| `GET /api/plugins`, `POST /api/plugins/<name>/reload` | |
| `GET /api/tools`, `POST /api/tools/<name> {arguments, session}` | те же тулы, что в MCP |
| `GET /api/entities/<entity>?col=val&props=1`, `/api/entities/<entity>/<key>` | `/api/records`, `/api/props/<entity>/<id>`, `/api/blobs/<id>?tail=` |
| `POST /api/ingest`, `/api/blobs` | приём данных от collector |
| `GET /api/agent/sessions`, `/api/agent/sessions/<адрес>` | `POST …/register`, `…/<адрес>/rename`, `…/<адрес>/send`, `…/<адрес>/tickets` |
| `POST /api/agent/hook` | хуки Claude Code |
| `GET /api/agent/listen?session=` | NDJSON-поток сообщений сессии |
| `POST /api/agent/new {prompt, folder, ticket, cli, open}` | ссылка на новую сессию |
| `POST /api/frontends/register` | регистрация фронтенда |
| `POST /api/code/complete {file, line, col, explicit?, trigger?}`, `POST /api/code/hover`, `GET /api/code/diagnostics?file=` | дополнение, документация, ошибки (LSP, иначе индекс); событие `code.diagnostics` |
| `GET/POST /api/threads`, `/api/threads/<id>`, `POST /api/batches`, `POST /api/threads/reply` | треды |
| `POST /mcp` | MCP (Streamable HTTP) |
| `/api/p/<plugin>/…` | маршруты плагинов |

## Устройство проекта и тесты

```
nspace/
  config.py, logs.py          конфиг (TOML), логи
  db/                         соединения, migrate.py, patches/
  core/bus.py jobs.py scheduler.py store.py
  plugin.py                   контракт плагинов, загрузчик, реестр MCP-тулов
  service.py                  сборка сервиса (full / collector)
  remote.py                   collector ↔ бэкенд
  agent/sessions.py claude.py сессии, inbox, транскрипты, хуки, pipe
  paths.py                    папки пользователя: конфиг, данные, логи, кеш
  threads.py                  треды и пачки (файлы JSONL)
  mcp.py                      MCP-сервер
  web/server.py static/       HTTP API, SSE, страница
  speech/                     STT, TTS, транслитерация, аудио
  code/                       навигация: index.py (общий индекс ворктри), lsp.py, treesitter.py, search.py, service.py
  code/patches/               database patches индекса кода
  plugins/                    core, claude, speech, visualizer, code, editor, lang_java, lang_kotlin
  ide/                        IDE: core.py (логика), server.py + web/ (окно), tui.py (терминал), launch.py
  hook.py client.py cli.py    хук Claude Code, CLI (только stdlib)
  agent_guide.md              инструкция для агента (тул nspace_help)
claude/skills/                скиллы для Claude Code
vscode/                       плагин VS Code
scripts/                      установка речевого сервиса и LSP-серверов
```

```
python -m unittest discover -s tests        # Python
cd vscode && npm test                       # якоря тредов
```
