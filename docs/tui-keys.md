# Клавиши в терминальном режиме: что не дойдёт и чем заменить

Окно IDE получает от системы *клавиши*: нажатие, отпускание, каждый модификатор отдельно. Программа в терминале
получает *байты*, в которые терминал перевёл нажатие. Между ними может стоять ssh (он передаёт байты без изменений)
и tmux или screen (они могут забрать или упростить клавишу). Отсюда три вида потерь:

1. **Такого события нет вообще.** Отпускание клавиши, Ctrl сам по себе, движение мыши с зажатым Ctrl.
2. **Два сочетания дают одни и те же байты.** В обычной (legacy) кодировке Ctrl+Shift+N — тот же байт 0x0E,
   что и Ctrl+N. Kitty keyboard protocol их различает. Textual 8.2.8 включает его первый уровень
   («disambiguate», `CSI >1u`), но только в тех терминалах, которые этот протокол понимают.
3. **Сочетание забирает терминал, оконный менеджер или tmux.** Например, Ctrl+Shift+T — новая вкладка,
   Ctrl+= — размер шрифта, Alt+F7 — перемещение окна в GNOME.

Проверять это нужно в каждом терминале. Для этого есть `nspace keys`. Утилита по очереди просит нажать каждое
сочетание окна IDE: действия из `app.js` и клавиши, которые обрабатываются вне их. Она записывает, что пришло, и
сохраняет отчёт в `<data>/keys/<терминал>-<время>.txt`. `x` — ничего не пришло, `q` — закончить.
Ниже — что следует из кодировок (пункты 1 и 2 проверены по таблице Textual) и из настроек терминалов по умолчанию
(пункт 3 нужно подтвердить отчётами).

## 1. Работает только пока зажат Ctrl: в терминале невозможно

| Где | Что делает | Почему не работает | Замена |
|---|---|---|---|
| **Ctrl+Tab** (переключатель) | Ctrl держат, Tab листает, отпускание Ctrl открывает | отпускания нет; к тому же Ctrl+Tab приходит как Tab, а Windows Terminal, GNOME Terminal и Konsole оставляют его себе | уже есть **Ctrl+E**: то же окно, но оно ждёт Enter и закрывается по Esc |
| Ctrl+цифра в открытом переключателе | открыть панель (1 Project, 3 Usages, 9 History, T Terminal…) | Ctrl+цифра не кодируется (см. ниже) | в окне Ctrl+E — цифра **без** Ctrl |
| Ctrl+наведение мыши в редакторе | подчёркивает ссылку, Ctrl+клик переходит к объявлению | движение мыши с Ctrl приходит только в режиме any-motion, а Ctrl+клик Windows Terminal и VTE отдают ссылкам | Ctrl+B |
| Ctrl+колесо | размер шрифта панели | колесо с Ctrl терминал оставляет себе (масштаб) | в терминале не нужно |
| Ctrl+клик, Shift+клик в истории git | выбрать несколько коммитов | Shift+клик терминал забирает под выделение текста, Ctrl+клик — под ссылки | Shift+стрелки (уже есть) и отметка коммита клавишей |

Других окон, которые закрываются по отпусканию клавиши, в GUI нет: обработчик `keyup` есть только у переключателя
(`app.js`) и у подсветки ссылок в редакторе (`editor.js`).

## 2. Склеиваются в обычной кодировке

Это касается всех терминалов без kitty-протокола: GNOME Terminal и других терминалов на VTE, Konsole, xterm,
tmux без `extended-keys`. Windows Terminal (и Windows, и WSL в нём) — нужно проверить: по сведениям на дату
написания полной поддержки там нет.

| Сочетание окна | Что делает | Что придёт | С чем столкнётся |
|---|---|---|---|
| Ctrl+Shift+A | Find Action | ctrl+a | — |
| Ctrl+Shift+N | Go to File | ctrl+n | **Go to Class** |
| Ctrl+Shift+F | Find in Files | ctrl+f | поиск в файле |
| Ctrl+Shift+S | Save All | ctrl+s | Save |
| Ctrl+Shift+O | Open Folder | ctrl+o | Open File |
| Ctrl+Shift+Z | Redo | ctrl+z | Undo |
| Ctrl+Shift+V | Visualizer | ctrl+v | вставка (терминал) |
| Ctrl+Alt+Shift+N | Go to Symbol | ctrl+alt+n | — |
| Ctrl+Alt+Shift+H | Call Hierarchy | ctrl+alt+h | **Git History** |
| Ctrl+Alt+Shift+G | граф: что ведёт сюда | ctrl+alt+g | **граф отсюда** |
| Ctrl+H | Type Hierarchy | backspace (0x08: Textual читает его как Backspace) | Backspace |
| Ctrl+1…9, Ctrl+0 | закладки, панели | цифра или ничего; Ctrl+2 = NUL, Ctrl+3 = Esc, Ctrl+4 = Ctrl+\\, Ctrl+5 = Ctrl+], Ctrl+6 = Ctrl+^, Ctrl+7 = Ctrl+_, Ctrl+8 = Backspace | ввод цифр, Esc |
| Ctrl+Shift+1…0 | поставить закладку | как Ctrl+цифра (или Ctrl+!, Ctrl+@…) | то же |
| Ctrl+Shift+\` | ветки и worktree | NUL = ctrl+@ | **Ctrl+Space (автодополнение)** |
| Ctrl+Space | автодополнение | NUL = ctrl+@ (может забрать IME) | Ctrl+Shift+\` |
| Ctrl+/ | закомментировать | 0x1F = ctrl+underscore | Ctrl+-, Ctrl+7 |
| Ctrl+Tab, Ctrl+Shift+Tab | переключатель | Tab, Shift+Tab | отступы |
| Ctrl+Enter | коммит, открыть из списка | Enter | Enter |
| Shift+Enter | терминал: новая строка | Enter | **выполнить команду** |
| Shift+Escape | скрыть панель | Escape | Escape |
| Ctrl+Alt+[ | предыдущий проект | Esc Esc = Escape | Escape |
| Ctrl+=, Ctrl+-, Ctrl+0 | масштаб окна | `=`/ничего, ctrl+underscore, `0`/ничего | в терминале не нужно |
| Ctrl+Alt+= / - / 0, Ctrl+Alt+Shift+= / - / 0 | шрифт редактора и интерфейса | alt+= и подобные | в терминале не нужно |

Kitty-протокол различает всё это в kitty, WezTerm, foot, Ghostty, Alacritty ≥ 0.13 и iTerm2 (с включённой
настройкой). Рассчитывать на него нельзя: на Ubuntu по умолчанию стоит GNOME Terminal, на Windows — Windows Terminal.

## 3. Забирает терминал или система (настройки по умолчанию; подтвердить через `nspace keys`)

| Сочетание | Что делает в IDE | Кто забирает |
|---|---|---|
| Ctrl+Shift+F | Find in Files | Windows Terminal (поиск), GNOME Terminal (поиск), Konsole (поиск) |
| Ctrl+Shift+N | Go to File | Windows Terminal, GNOME Terminal, Konsole (новое окно) |
| Ctrl+Shift+A | Find Action | GNOME Terminal (выделить всё) |
| Ctrl+Shift+V | Visualizer | все (вставка) |
| Ctrl+Tab, Ctrl+Shift+Tab | переключатель | Windows Terminal, GNOME Terminal, Konsole (вкладки) |
| Ctrl+PageUp / PageDown | вкладки редактора | GNOME Terminal (вкладки терминала) |
| Alt+1, Alt+0 | Project, Commit | GNOME Terminal, Konsole (вкладка N) |
| Alt+Shift+стрелки | вкладки, перенос строки | Windows Terminal (размер панели), Konsole |
| Alt+стрелки | методы, назад/вперёд | Windows Terminal — когда в окне несколько панелей (переход между ними) |
| Ctrl+=, Ctrl+-, Ctrl+0 | масштаб | все (шрифт терминала) |
| F11 | полный экран | Windows Terminal, GNOME Terminal, Konsole |
| F1, F10 | (TUI: Actions, следующий метод) | GNOME Terminal: справка, меню (отключается в настройках) |
| Alt+F7 | Find Usages | GNOME, Xfce и др.: переместить окно |
| Alt+F1 | Select In… | KDE: меню приложений; старые GNOME: обзор |
| Ctrl+F12 | File Structure | KDE Plasma: показать рабочий стол |
| Ctrl+Alt+Left / Right | назад / вперёд | GNOME (Ubuntu): рабочие столы |
| Ctrl+Alt+Shift+стрелки | показать или скрыть панели | GNOME: перенести окно на другой рабочий стол |
| Ctrl+Alt+F1…F6 | — | Linux: текстовые консоли (не у нас, но рядом) |
| **Ctrl+B** | Go to Declaration | **tmux** (префикс по умолчанию) |
| Ctrl+A | — | screen (префикс) |
| Ctrl+C | терминал IDE: прервать | Windows Terminal копирует, если есть выделение |

SSH сам по себе ничего не теряет: на удалённой машине программа получает то, что послал терминал на этой.
Значит, «Windows Terminal → ssh → Ubuntu» ведёт себя как Windows Terminal, а «… → tmux» — как tmux.
Ctrl+S и Ctrl+Q (XON/XOFF) доходят: Textual переводит терминал в raw-режим, и управление потоком выключено.

## 4. Расхождения самого TUI с окном

У TUI сейчас свои запасные клавиши, и часть из них значит в окне другое.

| Клавиша | В окне | В TUI |
|---|---|---|
| Ctrl+Q | Quick Documentation | выход |
| Ctrl+Alt+H | Git History | Call Hierarchy |
| Ctrl+D | Show Diff (в тексте — дублировать строку) | дублировать строку |
| F2 | следующая ошибка | Find in Files |
| F3 | найти следующее | Find Usages |
| F11 | полный экран | панель Project |
| F12 | — | панель Commit |
| F1 / F5 / F8 / F9 / F10 | — | Actions / Structure / Select In / методы |

Всё, что есть в окне, есть и в TUI (`nspace/ide/tui_extra.py`); то, у чего в терминале нет своей клавиши,
вызывается из F1 (Actions) под теми же названиями, что в окне:

- **Ctrl+E** — недавние файлы проекта и панели: при пустом фильтре цифра открывает панель
  (1 Project, 2 Agents, 3 Find Usages, 4 Chat, 5 Tickets, 6 Visualizations, 7 Terminal, 8 Bookmarks,
  9 Git history, 0 Commit). Только цифры: буква начинает фильтр. Буквы окна (T — Terminal) там идут с Ctrl.
- **Ctrl+F / Ctrl+R** — поиск и замена в файле (полоса под редактором: Enter и ↓ — следующее, ↑ — предыдущее,
  Alt+C — регистр, Enter в поле замены — заменить и дальше, Alt+A — заменить всё).
- **Ctrl+/** (приходит как Ctrl+_) — закомментировать; **Ctrl+Space** — автодополнение.
- Из F1: закладки, Quick Documentation, Next Highlighted Error, Save All, Compare with HEAD, история файла,
  Annotate with Git Blame (вкладка с авторами строк), Branches and Worktrees, Open File or Folder, Open Recent
  Project, Close Project, Next/Previous Project, Languages and Language Servers, Secrets, Exit and Stop Service,
  граф выполнения (отсюда, что ведёт сюда, метода).
- Плагины рисуют свои окна сами (`tui.py`, docs/plugins.md): Agents и Chat (сессии, чат, ввод, новая сессия,
  визуализации сессии), Tickets (доска в рамках: колонки, дорожки людей, карточки, очередь, окно тикета с кнопками),
  Terminal (оболочка в этом же терминале, `exit` — назад), визуализатор (`tools/term.js` в этом же терминале:
  пиксели sixel/kitty или Брайль, с озвучкой; Q — назад), граф выполнения деревом в нижней панели.
- Мышь: вкладки (клик — открыть, `×` — закрыть), проекты сверху (`＋` — открыть папку), строка состояния
  (ошибки, язык, позиция), `×` нижней панели, карточки, фильтры, люди и кнопки тикетов, списки и деревья.
- Границы панелей тянутся мышью: левая панель, нижняя, боковая панель тикетов, список сессий агентов; размеры
  запоминаются, двойной клик возвращает исходный.
- Команды агента `ide.*`: TUI выполняет то, что может (граф выполнения, визуализация, сообщение в чат,
  свои действия), а на остальное отвечает, что в терминале этого нет.

Клавиши для того, что сейчас только в F1, — задача замены через Ctrl+Q (ниже).

## Что из этого следует для замены через Ctrl+Q

- **Ctrl+Q как вводная клавиша** — один байт 0x11. Его не занимают ни Windows Terminal, ни GNOME Terminal,
  ни Konsole, ни tmux, ни screen, и после raw-режима он доходит. Но сейчас Ctrl+Q — это Quick Documentation в окне
  и выход в TUI. Им нужны другие клавиши, например Quick Doc — Ctrl+Q, Q, выход — Ctrl+Q, X.
- После Ctrl+Q надёжны **одиночные клавиши**: буквы, цифры, F-клавиши, стрелки, Enter, Esc. Модификаторы там
  лучше не использовать: они-то и теряются.
- Заменить нужно группы 1–3, кроме масштаба, шрифтов и полного экрана: в терминале их делает сам терминал.
  Переключатель уже заменён на Ctrl+E.
