"""Интеграционные тесты пайплайна на реальных файлах задания.

Проверяется то, что нельзя надёжно проверить юнит-тестом: точные числа
после очистки, идемпотентность повторного запуска, отсутствие ПДн в схеме
и витринах, полнота витрин.
"""

from __future__ import annotations

from typing import Any

import duckdb

from hireflow import pipeline
from hireflow.config import Settings
from hireflow.pii import EMAIL_RE, FORBIDDEN_PII_FIELDS, PHONE_RE

# Ожидаемые размеры таблиц после очистки реальных источников. Числа
# зафиксированы в документации и проверяются здесь, чтобы изменение правил
# не прошло незаметно.
EXPECTED: dict[str, int] = {
    "employers": 60,
    "candidates": 700,
    "candidate_resumes": 700,
    "vacancies": 496,
    "applications": 1461,
}

# Витрины, которые обязаны существовать и не содержать контактных строк.
MART_NAMES: list[str] = [
    "mart_funnel",
    "mart_time_to_hire",
    "mart_dropoff",
    "mart_vacancy_close",
]


def _scalar(connection: duckdb.DuckDBPyConnection, sql: str) -> Any:
    """Читает одно число из запроса, проверяя, что строка есть.

    Args:
        connection: соединение с временной БД.
        sql: запрос, возвращающий одну строку и одну колонку.

    Returns:
        Первое значение результата.

    Raises:
        AssertionError: если запрос не вернул строку; для тестов это означает
            сломанную витрину, и падать нужно здесь, а не на индексации None.
    """
    row: tuple[Any, ...] | None = connection.execute(sql).fetchone()
    assert row is not None
    return row[0]


def test_row_counts_match_rules(summary: dict[str, Any]) -> None:
    """Проверяет итоговые размеры таблиц после очистки.

    Args:
        summary: сводка прогона из fixture ``summary``.

    Note:
        Числа отражают правила R1–R9: 496 вакансий (минус 4 будущие и 4
        пересечения), 1461 отклик (минус 44 дубля, 5 инверсий дат и 29
        висячих ссылок).
    """
    assert summary["tables"]["employers"] == EXPECTED["employers"]
    assert summary["tables"]["candidates"] == EXPECTED["candidates"]
    assert summary["tables"]["vacancies"] == EXPECTED["vacancies"]
    assert summary["tables"]["applications"] == EXPECTED["applications"]
    assert summary["tables"]["candidate_resumes"] == EXPECTED["candidate_resumes"]


def test_one_command_is_idempotent(settings: Settings, summary: dict[str, Any]) -> None:
    """Проверяет, что повторный прогон не меняет таблицы и витрины.

    Args:
        settings: настройки с временной БД.
        summary: сводка первого прогона.

    Note:
        Это проверка свойства, а не реализация: сравниваются полные словари
        счётчиков, поэтому любое задвоение или потеря строки уронит тест.
    """
    again: dict[str, Any] = pipeline.run(settings)
    assert again["tables"] == summary["tables"]
    assert again["marts"] == summary["marts"]


def test_no_forbidden_pii_columns_or_values(settings: Settings) -> None:
    """Проверяет отсутствие ПДн в схеме и значениях.

    Args:
        settings: настройки с временной БД.

    Note:
        Три уровня проверки:

        1. в ``information_schema`` нет колонок ``full_name``/``phone``/
           ``email``/``resume_text``;
        2. в обезличенных резюме нет e-mail и телефона;
        3. ни в одной витрине нет символа ``@`` или телефона.
    """
    connection: duckdb.DuckDBPyConnection = duckdb.connect(
        str(settings.db_path), read_only=True
    )
    try:
        columns: list[tuple[str, str]] = connection.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'main'"
        ).fetchall()
        offenders: list[tuple[str, str]] = [
            (table, column) for table, column in columns if column in FORBIDDEN_PII_FIELDS
        ]
        assert offenders == []

        resumes: list[tuple[int, str]] = connection.execute(
            "SELECT candidate_id, resume_masked FROM candidate_resumes"
        ).fetchall()
        assert resumes
        for candidate_id, text in resumes:
            assert not EMAIL_RE.search(text), candidate_id
            assert not PHONE_RE.search(text), candidate_id

        for mart in MART_NAMES:
            for row in connection.execute(f"SELECT * FROM {mart}").fetchall():
                joined: str = " ".join(str(value) for value in row)
                assert "@" not in joined, (mart, row)
                assert not PHONE_RE.search(joined), (mart, row)
    finally:
        connection.close()


def test_marts_cover_every_category(settings: Settings, summary: dict[str, Any]) -> None:
    """Проверяет полноту витрин: все категории и все переходы.

    Args:
        settings: настройки с временной БД (нужны для независимого подсчёта
            пар регион × категория).
        summary: сводка прогона с размерами витрин.

    Note:
        Воронка — 7 категорий × 5 стадий. Точек отвала должно быть ровно
        ``4 × (число фактических пар регион × категория)``; число пар берётся
        из данных, а не из константы, поэтому тест не сломается при
        расширении справочника регионов.
    """
    assert summary["marts"]["mart_funnel"] == 7 * 5
    assert summary["marts"]["mart_time_to_hire"] == 7
    assert summary["marts"]["mart_vacancy_close"] == 7

    connection: duckdb.DuckDBPyConnection = duckdb.connect(
        str(settings.db_path), read_only=True
    )
    try:
        pairs: int = int(
            _scalar(
                connection,
                "SELECT count(*) FROM (SELECT DISTINCT v.region, v.category "
                "FROM applications a JOIN vacancies v USING (vacancy_id))",
            )
        )
    finally:
        connection.close()
    assert summary["marts"]["mart_dropoff"] == pairs * 4


def test_funnel_first_stage_equals_applications(settings: Settings) -> None:
    """Проверяет, что первая стадия воронки равна числу откликов.

    Args:
        settings: настройки с временной БД.

    Note:
        Если это не так, знаменатель конверсии посчитан по другой базе и все
        проценты в витрине неверны. Проверяются и отсутствие расхождений по
        категориям, и доля ``1.0`` у стадии ``response``.
    """
    connection: duckdb.DuckDBPyConnection = duckdb.connect(
        str(settings.db_path), read_only=True
    )
    try:
        total: int = int(_scalar(connection, "SELECT count(*) FROM applications"))
        bad: list[tuple[Any, ...]] = connection.execute(
            "SELECT category, applications, applications_reached FROM mart_funnel "
            "WHERE stage = 'response' AND applications_reached <> applications"
        ).fetchall()
        assert bad == []
        shares: float = float(
            _scalar(
                connection,
                "SELECT max(share_of_applications) FROM mart_funnel WHERE stage = 'response'",
            )
        )
        assert shares == 1.0
        assert total == EXPECTED["applications"]
    finally:
        connection.close()
