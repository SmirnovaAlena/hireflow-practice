"""HTTP API поверх витрин: только агрегаты, никаких сырых записей о людях.

Модуль отдаёт четыре витрины и служебный ``/health``:

``GET /health``
    статус, дата среза и число строк в витринах; используется для проверки
    «сервис поднялся и видит данные».
``GET /funnel``
    конверсия по стадиям воронки, опционально по одной категории.
``GET /time-to-hire``
    медиана и среднее дней от отклика до найма.
``GET /dropoff``
    потери между стадиями в разрезе региона и/или категории; ``loss_rank=1``
    отмечает худший переход.
``GET /vacancy-close``
    срок закрытия вакансии в днях от публикации.

Принципы:

* соединение с DuckDB открывается на чтение и закрывается в ``finally`` —
  API не может испортить витрины и не держит файл занятым;
* параметры проверяются по фактическим значениям витрины, неизвестное
  значение даёт ``400`` со списком ``allowed``, а не пустой ответ молча;
* если витрин нет, ответ ``503`` с подсказкой запустить пайплайн;
* в ответах нет ни одной строки ПДн: витрины содержат только агрегаты.

Документация и интерактивные примеры — ``/docs`` (генерируется FastAPI).
"""

from __future__ import annotations

import logging
from typing import Any

import duckdb
from fastapi import FastAPI, HTTPException, Query

from .config import Settings
from .warehouse import connect_read_only

log: logging.Logger = logging.getLogger(__name__)

# Приложение создаётся при импорте: uvicorn находит его по строке
# "hireflow.api:app". Соединение здесь не открывается — оно живёт один запрос.
app: FastAPI = FastAPI(
    title="HireFlow API",
    version="0.1.0",
    description="Витрины кейса HireFlow: воронка, time-to-hire, точки отвала, срок закрытия вакансий.",
)

# Витрины, которые обязан видеть /health. Если таблицы нет, запрос к ней
# упадёт — это честный сигнал, что пайплайн не запускался.
HEALTH_TABLES: list[str] = [
    "mart_funnel",
    "mart_time_to_hire",
    "mart_dropoff",
    "mart_vacancy_close",
]


def _connection() -> duckdb.DuckDBPyConnection:
    """Открывает соединение с витринами в режиме только чтения.

    Returns:
        Новое соединение DuckDB.

    Raises:
        HTTPException: ``503``, если файл БД отсутствует. Текст содержит
            команду, которую надо выполнить (``python -m hireflow run``).
        Закрывать соединение обязан вызывающий код.
    """
    settings: Settings = Settings.from_env()
    try:
        return connect_read_only(settings.db_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _rows(
    connection: duckdb.DuckDBPyConnection,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    """Выполняет SQL с параметрами и возвращает строки как словари.

    Args:
        connection: соединение DuckDB.
        sql: запрос с плейсхолдерами ``?``.
        params: значения параметров в порядке следования ``?``.

    Returns:
        Список словарей «колонка -> значение»; пустой список, если строк нет.
    """
    cursor: duckdb.DuckDBPyConnection = connection.execute(sql, list(params))
    columns: list[str] = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _scalar(connection: duckdb.DuckDBPyConnection, sql: str) -> Any:
    """Возвращает первое значение первого столбца запроса.

    Args:
        connection: соединение DuckDB.
        sql: запрос, возвращающий ровно одну строку и одну колонку.

    Returns:
        Значение из строки 0, колонки 0.

    Raises:
        RuntimeError: если запрос не вернул строку. Это признак сломанной
            витрины, а не пользовательской ошибки, поэтому не HTTP 400.
    """
    row: tuple[Any, ...] | None = connection.execute(sql).fetchone()
    if row is None:
        raise RuntimeError(f"запрос не вернул строк: {sql}")
    return row[0]


def _distinct(connection: duckdb.DuckDBPyConnection, table: str, column: str) -> list[str]:
    """Возвращает допустимые значения колонки витрины.

    Args:
        connection: соединение DuckDB.
        table: имя витрины (подставляется из кода, не из запроса).
        column: имя колонки (тоже из кода).

    Returns:
        Отсортированный список уникальных значений в строковом виде.
        Используется для проверки параметров и для поля ``allowed`` в ошибке.
    """
    result: list[tuple[str]] = connection.execute(
        f"SELECT DISTINCT {column} FROM {table} ORDER BY 1"
    ).fetchall()
    return [row[0] for row in result]


def _validate(param: str, value: str | None, allowed: list[str]) -> str | None:
    """Проверяет значение необязательного фильтра.

    Args:
        param: имя параметра для текста ошибки (``category``, ``region``).
        value: значение из query string; ``None`` означает «фильтр не задан».
        allowed: допустимые значения, полученные из витрины.

    Returns:
        ``value`` без изменений, если оно ``None`` или входит в ``allowed``.

    Raises:
        HTTPException: ``400`` с телом
            ``{"error": "...", "allowed": [...]}``, если значение неизвестно.
            Это позволяет клиенту исправить запрос, а не гадать.
    """
    if value is None:
        return None
    if value not in allowed:
        raise HTTPException(
            status_code=400,
            detail={"error": f"неизвестное значение параметра {param}", "allowed": allowed},
        )
    return value


@app.get("/health")
def health() -> dict[str, Any]:
    """Отдаёт статус сервиса и размеры витрин.

    Returns:
        ``{"status": "ok", "as_of": "2026-10-19", "marts": {имя: строки}}``.
        Используется для проверки «сервис жив и видит данные» без запроса
        бизнес-метрик.

    Raises:
        HTTPException: ``503``, если файл БД отсутствует.
    """
    settings: Settings = Settings.from_env()
    connection: duckdb.DuckDBPyConnection = _connection()
    try:
        counts: dict[str, int] = {
            table: int(_scalar(connection, f"SELECT count(*) FROM {table}"))
            for table in HEALTH_TABLES
        }
    finally:
        connection.close()
    return {"status": "ok", "as_of": settings.as_of.isoformat(), "marts": counts}


@app.get("/funnel")
def funnel(
    category: str | None = Query(default=None, description="Категория вакансии, например «Разработка»"),
) -> dict[str, Any]:
    """Отдаёт конверсию по стадиям воронки.

    Args:
        category: необязательный фильтр по категории; проверяется по
            ``mart_funnel.category``.

    Returns:
        ``{"unit": "application", "rows": [...]}``, где строка — категория,
        стадия, её индекс, число откликов категории, число дошедших до
        стадии, доля от всех откликов и шаговая конверсия. Без фильтра —
        7 категорий × 5 стадий = 35 строк.

    Raises:
        HTTPException: ``400`` на неизвестную категорию, ``503`` без витрин.
    """
    connection: duckdb.DuckDBPyConnection = _connection()
    try:
        category = _validate("category", category, _distinct(connection, "mart_funnel", "category"))
        where: str = "WHERE category = ?" if category else ""
        rows: list[dict[str, Any]] = _rows(
            connection,
            "SELECT category, stage, stage_idx, applications, applications_reached, "
            "share_of_applications, step_conversion FROM mart_funnel "
            f"{where} ORDER BY category, stage_idx",
            (category,) if category else (),
        )
    finally:
        connection.close()
    return {"unit": "application", "rows": rows}


@app.get("/time-to-hire")
def time_to_hire(
    category: str | None = Query(default=None, description="Категория вакансии"),
) -> dict[str, Any]:
    """Отдаёт медианное и среднее время от отклика до найма.

    Args:
        category: необязательный фильтр по категории.

    Returns:
        ``{"unit": "day", "base": "...", "rows": [...]}``; в строке —
        категория, число нанятых, медиана и среднее в днях. База — только
        отклики с датой стадии ``hired``; открытые воронки не входят.

    Raises:
        HTTPException: ``400`` на неизвестную категорию, ``503`` без витрин.
    """
    connection: duckdb.DuckDBPyConnection = _connection()
    try:
        category = _validate(
            "category", category, _distinct(connection, "mart_time_to_hire", "category")
        )
        where: str = "WHERE category = ?" if category else ""
        rows: list[dict[str, Any]] = _rows(
            connection,
            "SELECT category, hired_count, median_days, avg_days FROM mart_time_to_hire "
            f"{where} ORDER BY category",
            (category,) if category else (),
        )
    finally:
        connection.close()
    return {"unit": "day", "base": "нанятые отклики (hired_at заполнен)", "rows": rows}


@app.get("/dropoff")
def dropoff(
    region: str | None = Query(default=None, description="Регион вакансии"),
    category: str | None = Query(default=None, description="Категория вакансии"),
) -> dict[str, Any]:
    """Отдаёт потери между стадиями воронки по региону и категории.

    Args:
        region: необязательный фильтр по региону вакансии.
        category: необязательный фильтр по категории.

    Returns:
        ``{"unit": "application", "rows": [...]}``; строка содержит переход,
        сколько откликов дошли до каждой стороны, потери, их долю и
        ``loss_rank`` (1 — худший переход в группе). Без фильтров — 216
        строк: 54 пары регион × категория × 4 перехода.

    Raises:
        HTTPException: ``400`` на неизвестный регион/категорию, ``503`` без
        витрин.
    """
    connection: duckdb.DuckDBPyConnection = _connection()
    try:
        region = _validate("region", region, _distinct(connection, "mart_dropoff", "region"))
        category = _validate(
            "category", category, _distinct(connection, "mart_dropoff", "category")
        )

        clauses: list[str] = []
        params: list[str] = []
        if region:
            clauses.append("region = ?")
            params.append(region)
        if category:
            clauses.append("category = ?")
            params.append(category)
        where: str = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        rows: list[dict[str, Any]] = _rows(
            connection,
            "SELECT region, category, from_stage, to_stage, reached_from, reached_to, lost, "
            f"loss_share, loss_rank FROM mart_dropoff {where} ORDER BY region, category, loss_rank",
            tuple(params),
        )
    finally:
        connection.close()
    return {"unit": "application", "rows": rows}


@app.get("/vacancy-close")
def vacancy_close(
    category: str | None = Query(default=None, description="Категория вакансии"),
) -> dict[str, Any]:
    """Отдаёт срок закрытия вакансии в днях от публикации.

    Args:
        category: необязательный фильтр по категории.

    Returns:
        ``{"unit": "day", "base": "...", "rows": [...]}``; в строке —
        категория, число закрытых вакансий, медиана и среднее в днях.
        Считаются только вакансии с ``closed_at``; открытые не входят.

    Raises:
        HTTPException: ``400`` на неизвестную категорию, ``503`` без витрин.
    """
    connection: duckdb.DuckDBPyConnection = _connection()
    try:
        category = _validate(
            "category", category, _distinct(connection, "mart_vacancy_close", "category")
        )
        where: str = "WHERE category = ?" if category else ""
        rows: list[dict[str, Any]] = _rows(
            connection,
            "SELECT category, closed_vacancies, median_days, avg_days FROM mart_vacancy_close "
            f"{where} ORDER BY category",
            (category,) if category else (),
        )
    finally:
        connection.close()
    return {"unit": "day", "base": "закрытые вакансии (closed_at заполнен)", "rows": rows}
