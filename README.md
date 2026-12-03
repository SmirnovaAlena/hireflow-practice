# HireFlow — практика по инженерии данных

Кейс из `Практика.zip`: пять сырых источников HR-сервиса проходят извлечение,
профилирование, очистку и идемпотентную загрузку в DuckDB; поверх результата
построены четыре витрины и HTTP API. ПДн кандидатов в аналитический слой и API
не попадают.

Исходные материалы лежат ровно как выданы: `src/Практика/case-brief.md` (ТЗ)
и `src/Практика/data/` (5 источников + словарь полей).

## Что нужно

Все команды ниже вводятся в терминал:

- Windows — PowerShell (правый клик по «Пуск» → «Терминал»);
- macOS — Terminal (Spotlight → «Терминал»);
- Linux — любой терминал.

- **uv** — менеджер Python-зависимостей и виртуальных окружений; он же скачивает
  нужный интерпретатор. Проверено на `uv 0.13.5`. Установка:
  - Linux/macOS: `curl -LsSf https://astral.sh/uv/install.sh | sh`
  - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
  - либо `pipx install uv`
  - инструкция: <https://docs.astral.sh/uv/getting-started/installation/>

  После установки закройте и снова откройте терминал, затем проверьте:
  `uv --version` → строка вида `uv 0.13.5`.
- **Python 3.12** — отдельно ставить не нужно: версия зафиксирована в
  `.python-version`, `uv sync` создаст `.venv` на 3.12 и скачает интерпретатор,
  если его нет.
- **Редактор** для файла настроек — VS Code или «Блокнот».
- **git** для запуска не требуется.
- **Файл `.env`** не обязателен; как его создать — раздел
  «[Настройка через .env](#настройка-через-env-если-нужно)».

## Первый запуск: по шагам

**Шаг 0. Открыть терминал в папке проекта.** Все команды выполняются из
`data-engineering-01`, иначе Python не найдёт модуль `hireflow`.

Linux/macOS:

```bash
cd ~/dev/alena-tasks/data-engineering-01     # ваш путь может отличаться
```

Windows PowerShell:

```powershell
cd C:\Users\student\alena-tasks\data-engineering-01
```

Проверка, что вы в нужной папке: `ls` (macOS/Linux) или `dir` (Windows)
показывает `pyproject.toml`, `hireflow`, `src`, `tests`.

**Шаг 1. Поставить зависимости.**

```bash
uv sync
```

Создаёт `.venv` и ставит пакеты из `uv.lock`. При первом запуске может скачать
Python 3.12 — это нормально. В конце печатает `Resolved 25 packages` и
`Installed 23 packages`; при повторном запуске вместо установки будет
`Checked 23 packages`. Проверка: `uv run python -V` → `Python 3.12.x`.

**Шаг 2. Собрать данные.**

```bash
uv run python -m hireflow run
```

Читает 5 файлов из `src/Практика/data`, чистит их, строит
`data/warehouse.duckdb` и отчёты в `reports/`. В конце печатает JSON; в нём
`"tables": {"employers": 60, "vacancies": 496, ..., "applications": 1461}`.
Проверка: в папке `data` появился файл `warehouse.duckdb`. Повторный запуск
безопасен: данные не задваиваются.

**Шаг 3. Прогнать тесты.**

```bash
uv run pytest -q
```

Ожидаемо: `25 passed`.

**Шаг 4. Запустить API.**

```bash
uv run python -m hireflow serve
```

В терминале появится `Uvicorn running on http://127.0.0.1:8000`. Откройте в
браузере <http://127.0.0.1:8000/docs> — это список эндпоинтов с кнопкой
«Try it out». Остановить сервер: `Ctrl+C` в терминале. Если порт занят:
`uv run python -m hireflow serve --port 8011`, адрес —
<http://127.0.0.1:8011/docs>.

Почему везде `uv run`: команда запускает программу внутри окружения `.venv`.
Запись `python ...` без `uv run` может взять другой Python и не найти
установленные пакеты.

## Команды

| Команда | Что делает |
|---|---|
| `uv run python -m hireflow run` | extract → profile → transform → load → marts → отчёты |
| `uv run python -m hireflow profile` | только профилирование сырых источников |
| `uv run python -m hireflow raw-compare` | SQL по сырым данным и сравнение с очищенным слоем |
| `uv run python -m hireflow serve [--host] [--port]` | uvicorn поверх `hireflow.api:app` |

## Стек и почему выбран

| Слой | Технология | Почему именно она |
|---|---|---|
| Язык | Python 3.12, зафиксирован в `.python-version` | ориентир брифа; на 2803 записях хватает без отдельного вычислительного движка, код читается построчно |
| Зависимости | uv + `uv.lock` | сам ставит Python 3.12, фиксирует версии пакетов, запуск — одна команда `uv sync` |
| Хранение и SQL | DuckDB | один файл без сервера; аналитический SQL из коробки — `median`, `FILTER`, оконные функции; транзакции для идемпотентной перезагрузки; режим `read_only` для API |
| API | FastAPI + uvicorn | валидация параметров и OpenAPI-документация `/docs` генерируются автоматически; 5 эндпоинтов без ручных схем |
| Тесты | pytest | фикстуры на всю сессию и `parametrize`; 25 проверок, включая идемпотентность и отсутствие ПДн |
| Файлы, логи, CLI | стандартная библиотека: `csv`, `json`, `re`, `logging`, `argparse` | три формата источников разбираются без внешних зависимостей |

**Почему не альтернативы**

- **SQLite** — хранить и читать может (транзакции, `FILTER`, окна, read-only есть), но витрины пришлось бы переписать: в SQLite 3.50.4 нет `median`, `date_diff`, `CREATE OR REPLACE TABLE` и каста `::` (проверено). DuckDB даёт это сразу.
- **PostgreSQL** — сервер, роли, бэкапы и миграции ради одного файла данных и одного писателя; на этом объёме выгоды нет.
- **Только файлы без БД** — нет типов, транзакций, идемпотентной перезаписи и SQL для витрин.
- **pandas** — не нужен: разбор CSV/JSON укладывается в десятки строк stdlib, а правила очистки в чистом Python видны построчно.
- **Flask вместо FastAPI** — схемы и валидацию параметров пришлось бы писать вручную, `/docs` из коробки не было бы.

Почему не распределённый стек и что меняется при 10^8 строк в день — `docs/03-infrastructure.md`.

## Структура

```
data-engineering-01/
├── src/Практика/            # ТЗ и данные, как в архиве
├── hireflow/
│   ├── config.py            # переменные окружения, пути, дата среза
│   ├── extract.py           # CSV / JSON-массив / JSONL, ошибки по записям
│   ├── normalize.py         # регион, категория, зарплата, даты
│   ├── quality.py           # профиль: пропуски, дубли, ссылки, аномалии
│   ├── applications.py      # правила откликов R5–R7, R9
│   ├── transform.py         # вакансии и кандидаты (R1–R4, R8)
│   ├── pii.py               # поиск и вычищение телефонов/e-mail
│   ├── warehouse.py         # DDL, атомарная замена таблиц
│   ├── marts.py             # 4 витрины на SQL
│   ├── raw_queries.py       # 4 SQL по сырым таблицам, сравнение
│   ├── pipeline.py          # оркестрация
│   ├── cli.py               # run / profile / raw-compare / serve
│   └── api.py               # FastAPI
├── tests/                   # правила, идемпотентность, ПДн, API
├── docs/                    # отчёты по этапам брифа
└── data/, reports/          # генерируются, в git не попадают
```

## Настройка через .env (если нужно)

`.env` — обычный текстовый файл в корне проекта (`data-engineering-01/.env`)
со строками вида `ИМЯ=значение`. При запуске программа читает его; строки,
начинающиеся с `#`, игнорирует. В git файл не попадает (он в `.gitignore`),
шаблон — `.env.example`.

**Когда `.env` нужен:**

- исходные 5 файлов лежат не в `src/Практика/data`;
- нужна другая дата среза, например проверяете данные на другую дату;
- нужно писать базу или отчёты в другое место;
- нужен подробный лог (`DEBUG`).

Если ничего из этого не нужно, `.env` можно не создавать: работают значения по
умолчанию.

**Как создать файл.** Из папки `data-engineering-01`, любой способ:

```bash
# универсальный: Windows, macOS, Linux
uv run python -c "import shutil; shutil.copy('.env.example', '.env')"

# macOS / Linux
cp .env.example .env

# Windows PowerShell
Copy-Item .env.example .env

# Windows cmd
copy .env.example .env
```

**Как отредактировать.** Откройте `.env` в VS Code (`code .env`) или любом
редакторе. Пример содержимого — `.env.example`:

```dotenv
HIREFLOW_DATA_DIR=src/Практика/data
HIREFLOW_DB_PATH=data/warehouse.duckdb
HIREFLOW_REPORTS_DIR=reports
HIREFLOW_AS_OF=2026-10-19
HIREFLOW_STALE_DAYS=180
HIREFLOW_LOG_LEVEL=INFO
```

Правила:

- относительный путь считается от папки проекта;
- для папки вне проекта нужен абсолютный путь, на Windows — через `/`:
  `HIREFLOW_DATA_DIR=C:/Users/student/Downloads/data`;
- без кавычек и пробелов вокруг `=`.

Пример: данные лежат на рабочем столе Windows, дата среза — 1 июня 2026:

```dotenv
HIREFLOW_DATA_DIR=C:/Users/student/Desktop/data
HIREFLOW_AS_OF=2026-06-01
```

**Как проверить, что настройки применились:**

```bash
uv run python -c "from hireflow.config import Settings; s = Settings.from_env(); print(s.data_dir); print(s.as_of)"
```

Команда печатает итоговые значения: абсолютный путь к данным и дату среза.
Если путь неверный, `run` остановится с `FileNotFoundError` и именем
ненайденного файла — исправьте `HIREFLOW_DATA_DIR`.

**Приоритет:** переменная в командной строке важнее `.env`, а `.env` важнее
значений по умолчанию. Разово переопределить дату:

```bash
# macOS / Linux
HIREFLOW_AS_OF=2026-06-01 uv run python -m hireflow run
```

```powershell
# Windows PowerShell; действует до закрытия терминала
$env:HIREFLOW_AS_OF = "2026-06-01"; uv run python -m hireflow run
```

| Переменная | По умолчанию | Пример значения | Смысл |
|---|---|---|---|
| `HIREFLOW_DATA_DIR` | `src/Практика/data` | `C:/Users/student/Downloads/data` | каталог источников |
| `HIREFLOW_DB_PATH` | `data/warehouse.duckdb` | `backup/test.duckdb` | файл DuckDB |
| `HIREFLOW_REPORTS_DIR` | `reports` | `reports` | отчёты профилирования и сравнения |
| `HIREFLOW_AS_OF` | `2026-10-19` | `2026-06-01` | дата среза выгрузки |
| `HIREFLOW_STALE_DAYS` | `180` | `90` | порог «просроченной» открытой вакансии |
| `HIREFLOW_LOG_LEVEL` | `INFO` | `DEBUG` | уровень логов |

## Если что-то не работает

| Симптом | Причина | Что сделать |
|---|---|---|
| `uv: command not found` / «uv не является внутренней командой» | uv не установлен или терминал открыт до установки | установить uv (раздел «Что нужно»), закрыть и открыть терминал |
| PowerShell не даёт выполнить установочный скрипт | запрет на скрипты | `Set-ExecutionPolicy -Scope Process Bypass`, затем повторить команду установки |
| `python: command not found` | `python` не добавлен в PATH | не вызывать `python` напрямую, всегда `uv run python ...` |
| `No module named hireflow` | команда запущена не из `data-engineering-01` | выполнить `cd` в папку проекта (шаг 0) |
| `ModuleNotFoundError: No module named 'duckdb'` | не выполнен `uv sync` | `uv sync` |
| `Address already in use` | порт 8000 занят | `uv run python -m hireflow serve --port 8011` |
| API отвечает 503 | витрины не построены | `uv run python -m hireflow run` |
| `FileNotFoundError ... employers.csv` | в `HIREFLOW_DATA_DIR` нет файлов | проверить путь командой из раздела про `.env` |
| `uv run python -V` показывает не 3.12 | запуск без `uv run` | использовать `uv run python -V` |

## Что получилось на этих данных

| Показатель | Сырые данные | После пайплайна |
|---|---|---|
| Вакансии | 504 строки (320 CSV + 184 JSON) | 496: 4 будущие отброшены, 4 пересечения id слиты в пользу batch2 |
| Отклики | 1539 | 1461: −44 точных дубля, −5 инверсий дат, −15 висячих вакансий, −14 висячих кандидатов |
| Кандидаты | 700 | 700 публичных записей + 700 обезличенных резюме |
| Регионы | 22 варианта написания | 8 канонических |
| Витрины | — | 35 строк воронки, 7 time-to-hire, 216 точек отвала, 7 сроков закрытия |

Итоговая воронка по всем откликам: 1461 → 1014 просмотр → 431 интервью → 299 оффер
→ 248 найм. Больше всего теряется на переходе «просмотр → интервью»: 583 из 1014
(57.5%). Медиана time-to-hire: от 11 дней (Логистика) до 28.5 (Разработка).

## Безопасность ПДн

- В схему загружаются `candidate_id`, `city`, `registered_at`. Колонок
  `full_name`, `phone`, `email`, `resume_text` в БД нет — это проверяет тест
  `test_no_forbidden_pii_columns_or_values`.
- `resume_text` сохраняется только обезличенным (`[phone]`, `[email]`):
  35 из 700 резюме содержали ПДн (26 телефонов, 26 e-mail, 17 — оба).
- Витрины и API содержат только агрегаты; скан их значений на `@` и телефоны
  также в тестах.

## Сбои и восстановление

- Ошибка одной записи (битый JSON, невалидная дата, дубль, висячая ссылка) не
  роняет прогон: запись логируется, счётчик попадает в `reports/run_summary.json`.
- Прогон идемпотентен: таблицы пересоздаются в одной транзакции, повторный запуск
  даёт те же строки и витрины (`test_one_command_is_idempotent`).
- Резервная копия — файл `data/warehouse.duckdb` (или
  `EXPORT DATABASE 'backup'`); восстановление — вернуть файл на место либо
  повторить `uv run python -m hireflow run`, который восстановит слой из исходников.
- Если API отвечает 503, витрин нет: выполните `python -m hireflow run`.

## Документы по этапам

| Документ | Этап брифа |
|---|---|
| `docs/01-business-requirements.md` | вопросы заказчиков, полнота/актуальность/доступность, критерии приёмки |
| `docs/02-logical-model.md` | ER-модель и SQL по сырым данным |
| `docs/03-infrastructure.md` | обоснование файлов/DuckDB/СУБД и масштабирования |
| `docs/04-raw-vs-clean.md` | где и почему разошлись числа до и после очистки |
| `docs/05-data-quality.md` | правила очистки, профиль, обработка ошибок |
| `docs/06-api.md` | эндпоинты, примеры запросов и ответов |
