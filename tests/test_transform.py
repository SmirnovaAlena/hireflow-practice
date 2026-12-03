"""Юнит-тесты правил очистки и защиты ПДн.

Каждый тест проверяет одно правило из ``docs/05-data-quality.md`` на
маленьких ручных данных, чтобы падение сразу указывало на правило, а не на
весь пайплайн. Интеграционные числа проверяются отдельно в
``test_pipeline.py``.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from hireflow.normalize import (
    UNKNOWN_REGION,
    normalize_region,
    parse_salary_v1,
    parse_salary_v2,
)
from hireflow.pii import EMAIL_RE, PHONE_RE, scrub_text
from hireflow.applications import build_applications
from hireflow.transform import build_vacancies

# Дата среза для ручных примеров: всё позже неё считается «будущим».
AS_OF: date = date(2026, 10, 19)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Москва", "Москва"),
        ("москва", "Москва"),
        ("г. Москва", "Москва"),
        ("MSK", "Москва"),
        ("СПб", "Санкт-Петербург"),
        ("Питер", "Санкт-Петербург"),
        ("Екб", "Екатеринбург"),
        ("Нск", "Новосибирск"),
        ("Краснодар", "Краснодар"),
        ("Анапа", UNKNOWN_REGION),
        ("", UNKNOWN_REGION),
    ],
)
def test_region_aliases(raw: str, expected: str) -> None:
    """Проверяет, что варианты написания региона дают канонический город.

    Args:
        raw: исходное значение из источника.
        expected: ожидаемый результат нормализации.

    Note:
        Включает неизвестный город и пустую строку: оба должны стать
        ``UNKNOWN_REGION``, а не потеряться или остаться пустыми.
    """
    assert normalize_region(raw) == expected


def test_salary_text_invalid_values_become_null() -> None:
    """Проверяет разбор зарплаты batch1 и отбраковку опасных значений.

    Корректная пара сохраняется; отрицательный минимум, инвертированный
    диапазон и пустая строка дают ``(None, None)`` — «зарплата неизвестна».
    """
    assert parse_salary_v1("100000-150000") == (100000, 150000)
    assert parse_salary_v1("-210000-315000") == (None, None)
    assert parse_salary_v1("150000-100000") == (None, None)
    assert parse_salary_v1("") == (None, None)


def test_salary_json_negative_min_become_null() -> None:
    """Проверяет разбор зарплаты batch2 и отбраковку отрицательной границы.

    Структура ``{"min": ..., "max": ...}`` корректна; отрицательный минимум
    и ``None`` вместо объекта дают ``(None, None)``.
    """
    assert parse_salary_v2({"min": 100000, "max": 140000, "currency": "RUB"}) == (100000, 140000)
    assert parse_salary_v2({"min": -140000, "max": 195000}) == (None, None)
    assert parse_salary_v2(None) == (None, None)


def test_batch2_wins_on_overlap_and_future_rows_dropped() -> None:
    """Проверяет правила R1 и R4 на пересечении партий и будущей дате.

    batch1 содержит вакансию 1 (её же есть в batch2) и вакансию 2 с
    публикацией 2031 года. После слияния остаётся одна строка, побеждает
    batch2 (work_format, статус, зарплата), а будущая вакансия отброшена.
    """
    batch1: list[dict[str, Any]] = [
        {
            "vacancy_id": "1",
            "employer_id": "10",
            "title": "A",
            "category": "Разработка",
            "region": "Москва",
            "salary_range": "100000-120000",
            "status": "open",
            "published_at": "2025-01-01",
            "closed_at": "",
        },
        {
            "vacancy_id": "2",
            "employer_id": "10",
            "title": "B",
            "category": "Продажи",
            "region": "Москва",
            "salary_range": "90000-100000",
            "status": "open",
            "published_at": "2031-01-01",
            "closed_at": "",
        },
    ]
    batch2: list[dict[str, Any]] = [
        {
            "vacancy_id": 1,
            "employer_id": 10,
            "title": "A",
            "category": "Разработка",
            "region": "г. Москва",
            "salary": {"min": 110000, "max": 130000, "currency": "RUB"},
            "work_format": "remote",
            "status": "closed",
            "published_at": "2025-01-01",
            "closed_at": "2025-02-01",
        }
    ]
    rows: list[Any]
    stats: dict[str, int]
    rows, stats = build_vacancies(batch1, batch2, AS_OF)

    assert len(rows) == 1
    assert stats["duplicate_ids_across_batches"] == 1
    assert stats["dropped_published_in_future"] == 1
    row: Any = rows[0]
    assert row[0] == 1 and row[8] == "remote" and row[9] == "closed"
    assert row[5] == 110000 and row[12] == "batch2"


def _application(
    app_id: int,
    candidate: int,
    vacancy: int,
    applied: str,
    history: list[dict[str, Any]],
    stage: str = "viewed",
) -> dict[str, Any]:
    """Собирает один отклик в формате JSONL для теста правил R5–R9.

    Args:
        app_id: ``application_id``.
        candidate: ``candidate_id``.
        vacancy: ``vacancy_id``.
        applied: дата отклика ISO-строкой.
        history: история стадий списком ``{stage, changed_at}``.
        stage: текущая стадия отклика.

    Returns:
        Словарь с полями, которые читает ``build_applications``.
    """
    return {
        "application_id": app_id,
        "candidate_id": candidate,
        "vacancy_id": vacancy,
        "applied_at": applied,
        "stage": stage,
        "stage_history": history,
        "source": "site",
    }


def test_applications_dedup_dangling_and_history_rules() -> None:
    """Проверяет R5–R7 и R9 на одном наборе откликов.

    В данных специально есть точный дубль, висячая вакансия, висячий
    кандидат, инверсия даты истории и отклонённый отклик. Ожидается:
    остаются id 1 и 6; дубль и все невалидные строки попадают в свои
    счётчики; у отклонённого ``reached_stage_idx`` равен 2 (дошёл до
    интервью), а ``hired_at`` отсутствует.
    """
    history: list[dict[str, Any]] = [
        {"stage": "response", "changed_at": "2026-01-01"},
        {"stage": "viewed", "changed_at": "2026-01-02"},
    ]
    apps: list[dict[str, Any]] = [
        _application(1, 100, 10, "2026-01-01", history),
        _application(2, 100, 10, "2026-01-01", history),  # точный дубль
        _application(3, 100, 999, "2026-01-01", history),  # висячая вакансия
        _application(4, 999, 10, "2026-01-01", history),  # висячий кандидат
        _application(
            5,
            100,
            10,
            "2026-01-05",
            [
                {"stage": "response", "changed_at": "2026-01-01"},
                {"stage": "viewed", "changed_at": "2026-01-06"},
            ],
        ),  # changed_at раньше applied_at
        _application(
            6,
            101,
            10,
            "2026-01-01",
            [
                {"stage": "response", "changed_at": "2026-01-01"},
                {"stage": "viewed", "changed_at": "2026-01-02"},
                {"stage": "interview", "changed_at": "2026-01-05"},
                {"stage": "rejected", "changed_at": "2026-01-06"},
            ],
            stage="rejected",
        ),
    ]

    rows: list[Any]
    stats: dict[str, int]
    rows, stats = build_applications(
        apps, vacancy_ids={10}, candidate_ids={100, 101}, as_of=AS_OF
    )

    assert {row[0] for row in rows} == {1, 6}
    assert stats["duplicate_applications_dropped"] == 1
    assert stats["dropped_dangling_vacancy"] == 1
    assert stats["dropped_dangling_candidate"] == 1
    assert stats["dropped_history_before_applied"] == 1
    rejected: Any = next(row for row in rows if row[0] == 6)
    assert rejected[5] == 2  # дошёл до interview, rejected не двигает воронку
    assert rejected[6] is None


def test_scrub_text_removes_phone_and_email() -> None:
    """Проверяет маскирование ПДн и сохранность обычного текста.

    Телефон и e-mail исчезают, «13 лет» остаётся: правило не должно
    вычищать числа, не похожие на телефон. Дополнительно проверяется, что
    после замены регулярки больше ничего не находят.
    """
    text: str = "Контакты: тел. +7 (916) 073-37-54, e-mail ivan@example.org. Стаж 13 лет."
    masked: str = scrub_text(text)

    assert "ivan@example.org" not in masked
    assert "073-37-54" not in masked
    assert "13 лет" in masked
    assert not EMAIL_RE.search(masked)
    assert not PHONE_RE.search(masked)
