"""SQL-запросы по СЫРЫМ данным и сравнение с очищенным слоем.

Модуль закрывает второй этап брифа: показать, что числа на сырье и после
очистки различаются, и объяснить, почему. Сырые таблицы лежат в отдельной
схеме ``raw``:

* все поля — ``TEXT``, без приведения типов;
* обе партии вакансий объединены как есть, поэтому четыре пересекающихся
  ``vacancy_id`` остаются дважды — именно это и должен увидеть читатель;
* отклики не дедуплицированы, ссылки не проверены.

Запросы:

``q1_close_days_by_category_raw``
    средний срок закрытия по категориям — ответ на вопрос HR-директора на
    сырых данных;
``q2_funnel_current_stage_raw``
    распределение откликов по текущей стадии в разрезе категории;
``q3_duplicate_applications_by_vacancy_raw``
    вакансии, где строк отклика больше, чем уникальных кандидатов, — ответ
    на вопрос поддержки;
``q4_referential_integrity_raw``
    отклики без вакансии и без кандидата.

``compare`` дополнительно считает очищенные итоги и разницу. Результат
пишется CLI в ``reports/raw_vs_clean.json``.
"""

from __future__ import annotations

import json
import logging
from typing import Any, TypeAlias

import duckdb

from . import extract, warehouse
from .config import Settings

log: logging.Logger = logging.getLogger(__name__)

# Сырая таблица: (DDL из TEXT-колонок, строки). Тип строки — кортеж строк,
# потому что в raw-слое всё хранится текстом.
RawTable: TypeAlias = tuple[str, list[tuple[str, ...]]]

# Результат SQL-запроса: список строк, каждая — словарь «колонка -> значение».
QueryRows: TypeAlias = list[dict[str, Any]]


def _fetch(connection: duckdb.DuckDBPyConnection, sql: str) -> QueryRows:
    """Выполняет SQL и возвращает строки как словари.

    Args:
        connection: соединение DuckDB.
        sql: запрос без параметров; используется для отчётов, а не для
            пользовательского ввода, поэтому подстановка параметров не нужна.

    Returns:
        Список словарей по именам колонок из ``cursor.description``;
        пустой список, если запрос ничего не вернул.
    """
    cursor: duckdb.DuckDBPyConnection = connection.execute(sql)
    columns: list[str] = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def load_raw(connection: duckdb.DuckDBPyConnection, settings: Settings) -> dict[str, int]:
    """Создаёт схему ``raw`` и загружает в неё все пять источников как текст.

    Args:
        connection: открытое соединение DuckDB (тот же файл, что и витрины).
        settings: настройки; используется ``settings.data_dir``.

    Returns:
        Словарь «имя сырой таблицы -> число строк».

    Side effects:
        ``CREATE SCHEMA IF NOT EXISTS raw``; для каждой таблицы —
        ``CREATE OR REPLACE TABLE`` и вставка строк. Существующие очищенные
        таблицы и витрины не затрагиваются.

    Note:
        Вложенные объекты (``salary``, ``stage_history``) сериализуются в
        JSON-строку. Это сохраняет исходную структуру: сырой слой не должен
        ничего нормализовать.
    """
    data: extract.ExtractResult = extract.load_all(settings)
    connection.execute("CREATE SCHEMA IF NOT EXISTS raw")

    vacancies: list[tuple[str, ...]] = []
    for row in data.vacancies_batch1:
        vacancies.append(
            (
                str(row.get("vacancy_id", "")),
                str(row.get("employer_id", "")),
                str(row.get("title", "")),
                str(row.get("category", "")),
                str(row.get("region", "")),
                str(row.get("salary_range", "")),
                str(row.get("status", "")),
                str(row.get("published_at", "")),
                str(row.get("closed_at", "")),
                "batch1",
            )
        )
    for row in data.vacancies_batch2:
        vacancies.append(
            (
                str(row.get("vacancy_id", "")),
                str(row.get("employer_id", "")),
                str(row.get("title", "")),
                str(row.get("category", "")),
                str(row.get("region", "")),
                json.dumps(row.get("salary"), ensure_ascii=False),
                str(row.get("status", "")),
                str(row.get("published_at", "")),
                str(row.get("closed_at") or ""),
                "batch2",
            )
        )

    tables: dict[str, RawTable] = {
        "raw_employers": (
            "employer_id TEXT, name TEXT, industry TEXT, region TEXT, size_category TEXT",
            [
                (
                    str(r.get("employer_id", "")),
                    str(r.get("name", "")),
                    str(r.get("industry", "")),
                    str(r.get("region", "")),
                    str(r.get("size_category", "")),
                )
                for r in data.employers
            ],
        ),
        "raw_vacancies": (
            "vacancy_id TEXT, employer_id TEXT, title TEXT, category TEXT, region TEXT, "
            "salary_raw TEXT, status TEXT, published_at TEXT, closed_at TEXT, batch TEXT",
            vacancies,
        ),
        "raw_candidates": (
            "candidate_id TEXT, full_name TEXT, phone TEXT, email TEXT, city TEXT, "
            "resume_text TEXT, registered_at TEXT",
            [
                (
                    str(r.get("candidate_id", "")),
                    str(r.get("full_name", "")),
                    str(r.get("phone", "")),
                    str(r.get("email", "")),
                    str(r.get("city", "")),
                    str(r.get("resume_text", "")),
                    str(r.get("registered_at", "")),
                )
                for r in data.candidates
            ],
        ),
        "raw_applications": (
            "application_id TEXT, candidate_id TEXT, vacancy_id TEXT, applied_at TEXT, "
            "stage TEXT, source TEXT, history_json TEXT",
            [
                (
                    str(r.get("application_id", "")),
                    str(r.get("candidate_id", "")),
                    str(r.get("vacancy_id", "")),
                    str(r.get("applied_at", "")),
                    str(r.get("stage", "")),
                    str(r.get("source", "")),
                    json.dumps(r.get("stage_history"), ensure_ascii=False),
                )
                for r in data.applications
            ],
        ),
    }

    for name, (ddl, rows) in tables.items():
        connection.execute(f"CREATE OR REPLACE TABLE raw.{name} ({ddl})")
        if rows:
            width: int = ddl.count(",") + 1
            connection.executemany(
                f"INSERT INTO raw.{name} VALUES ({', '.join('?' for _ in range(width))})",
                rows,
            )

    counts: dict[str, int] = {
        "raw_employers": len(tables["raw_employers"][1]),
        "raw_vacancies": len(vacancies),
        "raw_candidates": len(tables["raw_candidates"][1]),
        "raw_applications": len(tables["raw_applications"][1]),
    }
    log.info("сырые таблицы: %s", counts)
    return counts


# Имя запроса -> SQL. Запросы намеренно написаны «наивно»: без дедупликации
# и слияния партий — так видно искажение, которое потом исправляет пайплайн.
RAW_QUERIES: dict[str, str] = {
    "q1_close_days_by_category_raw": """
        SELECT category,
               count(*) AS closed_vacancies,
               round(avg(date_diff('day', CAST(published_at AS DATE), CAST(closed_at AS DATE))), 1) AS avg_days
        FROM raw.raw_vacancies
        WHERE closed_at <> ''
        GROUP BY 1 ORDER BY 1
    """,
    "q2_funnel_current_stage_raw": """
        SELECT v.category, a.stage, count(*) AS applications
        FROM raw.raw_applications a
        JOIN raw.raw_vacancies v USING (vacancy_id)
        WHERE a.stage <> 'rejected'
        GROUP BY 1, 2 ORDER BY 1, 2
    """,
    "q3_duplicate_applications_by_vacancy_raw": """
        SELECT vacancy_id,
               count(*) AS raw_applications,
               count(DISTINCT candidate_id) AS distinct_candidates,
               count(*) - count(DISTINCT candidate_id) AS excess
        FROM raw.raw_applications
        GROUP BY 1
        HAVING count(*) > count(DISTINCT candidate_id)
        ORDER BY excess DESC, raw_applications DESC
        LIMIT 10
    """,
    "q4_referential_integrity_raw": """
        SELECT
            (SELECT count(*) FROM raw.raw_applications a
             WHERE NOT EXISTS (SELECT 1 FROM raw.raw_vacancies v WHERE v.vacancy_id = a.vacancy_id))
                AS applications_missing_vacancy,
            (SELECT count(*) FROM raw.raw_applications a
             WHERE NOT EXISTS (SELECT 1 FROM raw.raw_candidates c WHERE c.candidate_id = a.candidate_id))
                AS applications_missing_candidate
    """,
}


def run_raw_queries(connection: duckdb.DuckDBPyConnection) -> dict[str, QueryRows]:
    """Выполняет все запросы из ``RAW_QUERIES`` по схеме ``raw``.

    Args:
        connection: соединение DuckDB, где уже загружен сырой слой.

    Returns:
        Словарь «имя запроса -> список строк». Порядок ключей совпадает с
        ``RAW_QUERIES``, поэтому JSON читается предсказуемо.
    """
    return {name: _fetch(connection, sql) for name, sql in RAW_QUERIES.items()}


def compare(settings: Settings) -> dict[str, Any]:
    """Считает сырые и очищенные итоги и их разницу.

    Args:
        settings: настройки с путями к БД и данным.

    Returns:
        Словарь с ключами ``as_of``, ``raw_counts``,
        ``raw_application_totals``, ``raw_queries``, ``clean``,
        ``clean_close_days_by_category`` и ``difference``. Последний содержит
        ``raw_applications_minus_clean`` и ``duplicate_extra_rows`` — те самые
        числа, которые объясняют расхождение выгрузок.

    Raises:
        FileNotFoundError: файла БД нет или витрины ещё не построены —
            ``warehouse.connect`` создаст файл, но запросы к ``applications``
            упадут. Поэтому команду запускают после ``python -m hireflow run``.

    Side effects:
        Создаёт/перезаписывает схему ``raw`` в том же файле DuckDB. Витрины и
        очищенные таблицы не меняются. Пишет итоговую разницу в лог.
    """
    connection: duckdb.DuckDBPyConnection = warehouse.connect(settings.db_path)
    try:
        raw_counts: dict[str, int] = load_raw(connection, settings)
        raw: dict[str, QueryRows] = run_raw_queries(connection)
        raw_totals: dict[str, Any] = _fetch(
            connection,
            """
            SELECT count(*) AS rows,
                   count(DISTINCT (candidate_id, vacancy_id, applied_at)) AS distinct_tuples
            FROM raw.raw_applications
            """,
        )[0]
        clean: dict[str, Any] = {
            "applications": _fetch(connection, "SELECT count(*) AS rows FROM applications")[0]["rows"],
            "vacancies": _fetch(connection, "SELECT count(*) AS rows FROM vacancies")[0]["rows"],
            "batch2_wins_examples": _fetch(
                connection,
                "SELECT vacancy_id, status, salary_min, salary_max, source_batch "
                "FROM vacancies WHERE vacancy_id IN (1200, 1244, 1261, 1307) ORDER BY vacancy_id",
            ),
        }
        clean_close: QueryRows = _fetch(
            connection,
            "SELECT category, closed_vacancies, median_days, avg_days "
            "FROM mart_vacancy_close ORDER BY category",
        )
    finally:
        connection.close()

    difference: int = raw_totals["rows"] - clean["applications"]
    result: dict[str, Any] = {
        "as_of": settings.as_of.isoformat(),
        "raw_counts": raw_counts,
        "raw_application_totals": raw_totals,
        "raw_queries": raw,
        "clean": clean,
        "clean_close_days_by_category": clean_close,
        "difference": {
            "raw_applications_minus_clean": difference,
            "duplicate_extra_rows": raw_totals["rows"] - raw_totals["distinct_tuples"],
        },
    }
    log.info("сравнение сырого и очищенного слоя: %s", result["difference"])
    return result
