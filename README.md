# Claude: настройки экономии лимитов (для 3D-моделирования)

Готовая схема, которая обкатана с октября 2026: Claude отдаёт простую работу бесплатным моделям, помнит прошлые
разговоры через Obsidian, не тащит в контекст лишнее и отвечает коротко. Здесь — главная инструкция; остальные
части лежат в соседних репозиториях.

| Репозиторий | Что внутри |
|---|---|
| **Claude_settings** (этот) | правила `CLAUDE.md`, скрипты-помощники, хуки, агент, установщик `install.py` |
| [Frellmapi_settings](https://github.com/hotor03-byte/Frellmapi_settings) | FreeLLMAPI — шлюз к бесплатным моделям: какие ключи получить, настройки |
| [obsidian_settings](https://github.com/hotor03-byte/obsidian_settings) | заготовка хранилища памяти Obsidian |
| [3d-skill](https://github.com/hotor03-byte/3d-skill) | навык `3d-print-bambu` и установка text-to-cad, img2threejs |

## Откуда экономия

| Мера | Что даёт |
|---|---|
| FreeLLMAPI + `ask_freellmapi`, `fl-code.py`, `fl-doc.py`, `fl-review.py` | тексты, переводы, черновики, мелкие скрипты делают бесплатные модели; Claude только ставит задачу и проверяет |
| Плагин **caveman** | ответы Claude короче в 2–3 раза — меньше выходных токенов |
| Память в **Obsidian** + хук при старте | Claude не расспрашивает заново и не перечитывает проект: короткий индекс грузится сам |
| `skill-tiers.py` | из ~300 навыков ECC полностью видны ~16 нужных; остальные только по имени — их описания не съедают контекст каждого хода |
| Лестница моделей (`CLAUDE.md`) | рутина — на Sonnet, поиск — на Haiku, Opus — только для плана и сложного |
| Правило «≥ 90 % лимита» | при подходе к лимиту Claude переводит всю работу на бесплатные модели |
| Мало коннекторов | описание каждого MCP-коннектора читается на каждом ходу; лишние выключены |

Подробно, что и почему, — [docs/КОННЕКТОРЫ-ПЛАГИНЫ-АГЕНТЫ.md](docs/КОННЕКТОРЫ-ПЛАГИНЫ-АГЕНТЫ.md).

## Установка по шагам (Windows)

Порядок важен: каждый шаг опирается на предыдущий.

### 1. Программы
Поставить (кнопкой из Магазина или командами в PowerShell):

```powershell
winget install OpenJS.NodeJS.LTS
winget install Python.Python.3.13
winget install Git.Git
winget install astral-sh.uv
winget install GitHub.cli
```

* **Claude Desktop** — с claude.ai/download, войти в аккаунт. Работать во вкладке **Code**.
* **Obsidian** — obsidian.md.
* После установки закрыть и снова открыть PowerShell, проверить: `node -v`, `python --version`, `git --version`, `uv --version`.
* Важно: `python3` в Windows — заглушка Магазина. Везде пишем `python`.

### 2. FreeLLMAPI
По инструкции [Frellmapi_settings](https://github.com/hotor03-byte/Frellmapi_settings): поставить программу,
добавить ключи бесплатных поставщиков, включить автозапуск. Записать себе **API-ключ FreeLLMAPI**
(Settings → API Key) — он нужен на шаге 5.

### 3. Хранилище памяти Obsidian
По инструкции [obsidian_settings](https://github.com/hotor03-byte/obsidian_settings): скопировать заготовку в
`Документы\memory\ClaudeMemory`, открыть её в Obsidian, заполнить `Профиль.md`.

### 4. ECC — агенты, навыки, правила
[ECC](https://github.com/affaan-m/ECC) — набор из ~70 агентов и ~300 навыков. Ставим ту же версию, что
проверена (2.2.3):

```powershell
npx --yes --package ecc-universal@2.2.3 ecc install --target claude --profile full --enable-hooks
```

ECC ставится **до** наших настроек: он пишет свои хуки в `settings.json` и правила в `~/.claude/rules/ecc/`, а
`install.py` потом дописывает своё, ничего не стирая. Если ECC обновляли позже и наши хуки пропали — снова
`python install.py --apply`.

### 5. Настройки Claude (этот репозиторий)
**Закрыть Claude Desktop** (иначе он перезапишет `~/.claude.json`). Затем:

```powershell
gh repo clone hotor03-byte/Claude_settings $HOME\Claude_settings
cd $HOME\Claude_settings
python install.py
```

Это только план: что будет скопировано и дописано. Если всё верно:

```powershell
python install.py --apply
```

Установщик спросит ключ FreeLLMAPI (ввод скрыт). Он:
* копирует `scripts/`, `agents/`, `rules/local/` в `%USERPROFILE%\.claude\`;
* ставит `CLAUDE.md` с путём к хранилищу (другая папка — `--vault "D:\мои\заметки"`);
* дописывает в `settings.json` хуки при старте чата (память, проверка FreeLLMAPI), переменные и плагин caveman;
* дописывает в `~/.claude.json` коннекторы `freellmapi` (через локальный мост) и `context7`.

Каждый изменённый файл сохраняется рядом с пометкой `.bak-<дата>`. Повторный запуск безопасен.

### 6. 3D-навыки
По инструкции [3d-skill](https://github.com/hotor03-byte/3d-skill): text-to-cad, img2threejs и навык
`3d-print-bambu` с параметрами своего принтера.

### 7. Спрятать лишние навыки
После шагов 4–6, когда все навыки на месте:

```powershell
python $HOME\.claude\scripts\skill-tiers.py
python $HOME\.claude\scripts\skill-tiers.py --apply
```

Первая команда показывает, сколько навыков останется видимыми, вторая записывает. Список видимых — `ON` в
начале скрипта; свой навык добавить туда и запустить `--apply` снова.

### 8. Плагин caveman
Открыть Claude Desktop → вкладка Code. Плагин подхватывается из `settings.json`. Если в новом чате нет
сообщения «CAVEMAN MODE ACTIVE», поставить вручную: в поле ввода `/plugin` → Marketplaces → Add →
`JuliusBrussee/caveman` → установить `caveman`. Выключить в чате: «stop caveman», включить: `/caveman`.

### 9. Коннекторы claude.ai
Настройки → Connectors (Коннекторы). Что включить, что выключить —
[docs/КОННЕКТОРЫ-ПЛАГИНЫ-АГЕНТЫ.md](docs/КОННЕКТОРЫ-ПЛАГИНЫ-АГЕНТЫ.md). Коротко: держать включёнными только
то, чем пользуешься каждый день.

## Проверка

Новый чат во вкладке Code:

1. В начале — ответ коротким стилем (caveman) и без вопроса «кто вы»: память подгрузилась.
2. Написать: «вызови healthcheck FreeLLMAPI». Ответ — список поставщиков. Если «FreeLLMAPI не запущен» —
   запустить программу и повторить (переподключать чат не нужно).
3. Написать: «переведи через FreeLLMAPI на английский: деталь печатается без поддержек». Claude должен
   вызвать `ask_freellmapi`, а не переводить сам.
4. В PowerShell:
   ```powershell
   python $HOME\.claude\scripts\fl-doc.py --help
   ```
   Справка без ошибок — помощники на месте.
5. Написать: «сделай кубик 20 мм с отверстием 5 мм под печать». Claude должен начать с навыка
   `3d-print-bambu` и отдать STL.

## Если что-то не так

| Симптом | Что делать |
|---|---|
| «FreeLLMAPI не запущен» | Пуск → FreeLLMAPI; включить автозапуск (см. Frellmapi_settings) |
| `ask_freellmapi`: 401 | ключ в `~/.claude.json` устарел: `python install.py --apply` после удаления блока `freellmapi` из `mcpServers` |
| все модели отвечают 429 | кончилась дневная квота поставщиков; Claude сам работает дальше. Добавить ключи поставщиков |
| модель «не найдена» | имена моделей меняются: попросить Claude «сверь цепочки fl-models.json с list_models» |
| память не подгружается | папка хранилища не там: `python install.py --apply --vault "<путь>"` |
| навыка нет в списке | после установки навыков — новый чат; видимость — шаг 7 |

## Что сознательно не входит
* **Flint (OpenCode)** — агент на бесплатных моделях, который сам читает и правит файлы. Медленный (до 10 мин),
  нужен редко; для 3D хватает `fl-code.py`.
* Мои личные проекты, заметки, ключи и замеры — только общие правила и скрипты.

## Обновление
```powershell
cd $HOME\Claude_settings; git pull; python install.py --apply
```
