"""Загрузка результата в DuckDB: схема, атомарная замена, чтение.

Модуль — слой Load в ETL. Таблицы пересоздаются целиком внутри одной
транзакции: ``DROP``/``CREATE``/``INSERT`` для всех таблиц, затем ``COMMIT``.
Поэтому повторный прогон не задваивает строки и не оставляет
полузагруженное состояние: либо новая версия всех таблиц, либо старая.

Порядок колонок в ``SCHEMA`` совпадает с порядком элементов кортежей,
которые возвращает ``hireflow.transform``. Несовпадение ширины кортежа —
ошибка программиста, а не данных, поэтому она поднимается как
``ValueError`` и откатывает транзакцию.

Витрины строятся отдельно (``hireflow.marts``) и тоже через
``CREATE OR REPLACE TABLE``; список принадлежащих проекту таблиц — в
``OWNED_TABLES``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, TypeAlias

import duckdb

log: logging.Logger = logging.getLogger(__name__)

# Имя таблицы -> (DDL колонок, число колонок). Число нужно, чтобы проверить
# ширину кортежа до вставки и не получить загадочную ошибку DuckDB.
SCHEMA: dict[str, tuple[str, int]] = {
    "employers": (
        "employer_id BIGINT PRIMARY KEY, name TEXT, industry TEXT, region TEXT, size_category TEXT",
        5,
    ),
    "vacancies": (
        "vacancy_id BIGINT PRIMARY KEY, employer_id BIGINT, title TEXT, category TEXT, "
        "region TEXT, salary_min BIGINT, salary_max BIGINT, currency TEXT, work_format TEXT, "
        "status TEXT, published_at DATE, closed_at DATE, source_batch TEXT",
        13,
    ),
    "candidates": ("candidate_id BIGINT PRIMARY KEY, city TEXT, registered_at DATE", 3),
    "candidate_resumes": ("candidate_id BIGINT PRIMARY KEY, resume_masked TEXT", 2),
    "applications": (
        "application_id BIGINT PRIMARY KEY, candidate_id BIGINT, vacancy_id BIGINT, "
        "applied_at DATE, stage TEXT, reached_stage_idx INTEGER, hired_at DATE, source TEXT",
        8,
    ),
}

# Витрины, которые строит `hireflow.marts`. Здесь они нужны только для
# подсчёта строк и для тестов, что ничего не потерялось.
MARTS: tuple[str, ...] = (
    "mart_funnel",
    "mart_time_to_hire",
    "mart_dropoff",
    "mart_vacancy_close",
)

# Все таблицы, которые принадлежат проекту и пересоздаются пайплайном.
OWNED_TABLES: tuple[str, ...] = tuple(SCHEMA) + MARTS

# Строка таблицы: значения разной природы (int, str, date, None), поэтому
# общий тип — `object`. Конкретные раскладки описаны в `hireflow.transform`.
TableRows: TypeAlias = list[tuple[object, ...]]


def connect(path: Path) -> duckdb.DuckDBPyConnection:
    """Открывает (при необходимости создаёт) файл DuckDB для записи.

    Args:
        path: путь к файлу БД, например ``data/warehouse.duckdb``.

    Returns:
        Открытое соединение DuckDB.

    Side effects:
        Создаёт родительский каталог, если его нет, и сам файл БД при первом
        подключении.

    Note:
        Закрывать соединение обязан вызывающий код (``try/finally``):
        контекстный менеджер DuckDB управляет транзакцией, но не закрывает
        подключение.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(path))


def connect_read_only(path: Path) -> duckdb.DuckDBPyConnection:
    """Открывает существующий файл DuckDB только на чтение.

    Args:
        path: путь к файлу БД.

    Returns:
        Соединение в режиме ``read_only``: API не может случайно изменить
        витрины.

    Raises:
        FileNotFoundError: файла нет, то есть пайплайн ещё не запускался.
            Текст ошибки подсказывает выполнить ``python -m hireflow run``.
    """
    if not path.exists():
        raise FileNotFoundError(
            f"нет витрин по пути {path}: сначала выполните `python -m hireflow run`"
        )
    return duckdb.connect(str(path), read_only=True)


def replace_tables(
    connection: duckdb.DuckDBPyConnection,
    tables: dict[str, TableRows],
) -> None:
    """Атомарно пересоздаёт все таблицы схемы из подготовленных строк.

    Args:
        connection: открытое соединение DuckDB.
        tables: имя таблицы -> список кортежей. Ключи должны быть из
            ``SCHEMA``; отсутствующая таблица создаётся пустой. Лишние ключи
            игнорируются намеренно: пайплайн передаёт только свои таблицы.

    Returns:
        ``None``.

    Raises:
        ValueError: если ширина кортежа не совпадает с ``SCHEMA``. Сообщение
            содержит имя таблицы, ожидаемое и фактическое число колонок.
        Exception: любая ошибка DuckDB при вставке (например, нарушение
            PRIMARY KEY) пробрасывается после ``ROLLBACK``.

    Side effects:
        В одной транзакции: ``DROP TABLE IF EXISTS``, ``CREATE TABLE``,
        ``executemany INSERT`` для каждой таблицы, ``COMMIT``. При ошибке —
        ``ROLLBACK``, и в БД остаётся предыдущая версия данных. Пишет в лог
        число строк по каждой таблице.
    """
    connection.execute("BEGIN TRANSACTION")
    try:
        for name, (ddl, width) in SCHEMA.items():
            connection.execute(f"DROP TABLE IF EXISTS {name}")
            connection.execute(f"CREATE TABLE {name} ({ddl})")

            rows: TableRows = tables.get(name, [])
            for row in rows:
                if len(row) != width:
                    raise ValueError(
                        f"{name}: ожидалось {width} колонок, пришло {len(row)}"
                    )

            if rows:
                placeholders: str = ", ".join("?" for _ in range(width))
                connection.executemany(
                    f"INSERT INTO {name} VALUES ({placeholders})", rows
                )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise

    log.info(
        "загружено: %s",
        ", ".join(f"{name}={len(tables.get(name, []))}" for name in SCHEMA),
    )


def table_counts(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Считает строки во всех таблицах и витринах проекта.

    Args:
        connection: открытое соединение DuckDB (обычно после ``replace_tables``
            и ``marts.build``).

    Returns:
        Словарь «имя таблицы -> число строк» для ``OWNED_TABLES``. Если
        таблицы ещё нет, значение ``0`` — это удобно для тестов и сводки.

    Note:
        Наличие таблицы проверяется через ``information_schema.tables``,
        чтобы запрос к отсутствующей витрине не падал.
    """
    counts: dict[str, int] = {}
    for name in OWNED_TABLES:
        exists_row: tuple[Any, ...] | None = connection.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?", [name]
        ).fetchone()
        if exists_row is None or not exists_row[0]:
            counts[name] = 0
            continue
        count_row: tuple[Any, ...] | None = connection.execute(
            f"SELECT count(*) FROM {name}"
        ).fetchone()
        counts[name] = int(count_row[0]) if count_row is not None else 0
    return counts
