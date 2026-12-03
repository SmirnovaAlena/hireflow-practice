"""Очистка справочников: слияние партий вакансий и кандидаты (R1, R4, R8).

Модуль выполняет часть преобразования (Transform в ETL): берёт распакованные
списки ``dict`` из ``hireflow.extract`` и возвращает кортежи для
``hireflow.warehouse``. Нормализация региона, категории и зарплаты лежит в
``hireflow.normalize``; правила откликов — в ``hireflow.applications``.

Правила, которые применяются здесь:

====  =====================================================================
R1    вакансии двух партий объединяются по ``vacancy_id``; при совпадении
      побеждает batch2 — более новая система;
R4    вакансия с ``published_at`` позже даты среза отбрасывается как ошибка
      выгрузки;
R8    ПДн кандидата не переносятся: ФИО/телефон/e-mail не входят в схему,
      ``resume_text`` маскируется до сохранения в ``candidate_resumes``.
====  =====================================================================

Неизвестные категориальные значения не теряются: регион становится
``«Неизвестно»``, статус/формат работы — ``unknown``, а счётчики
``unknown_*`` показывают масштаб. Пути в ``dict`` могут быть строками (CSV)
или числами (JSON) — функции приведения это скрывают.

Строки таблиц — кортежи фиксированной ширины; порядок полей совпадает с DDL
в ``hireflow.warehouse.SCHEMA`` и описан в type alias ниже.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date
from typing import Any, TypeAlias, cast

from .normalize import (
    STATUSES,
    UNKNOWN_REGION,
    WORK_FORMATS,
    normalize_category,
    normalize_region,
    optional_int,
    parse_date,
    parse_salary_v1,
    parse_salary_v2,
)
from .pii import scrub_text

log: logging.Logger = logging.getLogger(__name__)

# Вакансия после слияния партий: vacancy_id, employer_id, title, category,
# region, salary_min, salary_max, currency, work_format, status,
# published_at, closed_at, source_batch.
VacancyRow: TypeAlias = tuple[
    int,
    int | None,
    str,
    str,
    str,
    int | None,
    int | None,
    str | None,
    str,
    str,
    date,
    date | None,
    str,
]

# Публичные данные кандидата: только id, город и дата регистрации.
CandidateRow: TypeAlias = tuple[int, str, date]

# Обезличенный текст резюме: id и текст с [phone]/[email].
ResumeRow: TypeAlias = tuple[int, str]


def build_vacancies(
    batch1: list[dict[str, Any]],
    batch2: list[dict[str, Any]],
    as_of: date,
) -> tuple[list[VacancyRow], dict[str, int]]:
    """Объединяет две партии вакансий в одну таблицу по правилам R1 и R4.

    Args:
        batch1: строки ``vacancies_batch1.csv``; зарплата — строка
            ``"min-max"``, ``work_format`` отсутствует.
        batch2: объекты ``vacancies_batch2.json``; зарплата — вложенный
            объект, ``work_format`` присутствует.
        as_of: дата среза; публикации позже неё считаются ошибкой выгрузки.

    Returns:
        Пара ``(rows, stats)``:

        * ``rows`` — по одной ``VacancyRow`` на уникальный ``vacancy_id``;
          при пересечении id побеждает batch2 (R1);
        * ``stats`` — счётчики: ``duplicate_ids_across_batches``,
          ``dropped_invalid_vacancy``, ``dropped_published_in_future``,
          ``invalid_salary_nulled``, ``unknown_region``, ``unknown_status``.

    Side effects:
        Пишет итоговое число строк и статистику в лог уровня INFO.

    Note:
        Записи с неразбираемой датой или без ``vacancy_id`` не роняют прогон:
        они увеличивают ``dropped_invalid_vacancy``. Неизвестный регион,
        статус или формат работы сохраняются как ``«Неизвестно»``/``unknown``,
        чтобы потеря была видна в отчёте.
    """
    stats: Counter[str] = Counter()
    rows: dict[int, VacancyRow] = {}

    overlap: set[str] = {str(row.get("vacancy_id")) for row in batch1} & {
        str(row.get("vacancy_id")) for row in batch2
    }
    stats["duplicate_ids_across_batches"] = len(overlap)

    for row in batch1:
        vacancy_id: int | None = optional_int(row.get("vacancy_id"))
        published: date | None = parse_date(row.get("published_at"))
        if vacancy_id is None or published is None:
            stats["dropped_invalid_vacancy"] += 1
            continue
        if published > as_of:
            stats["dropped_published_in_future"] += 1
            continue

        salary_min: int | None
        salary_max: int | None
        salary_min, salary_max = parse_salary_v1(row.get("salary_range"))
        salary_text: str = str(row.get("salary_range") or "").strip()
        if (salary_min, salary_max) == (None, None) and salary_text:
            stats["invalid_salary_nulled"] += 1

        region: str = normalize_region(row.get("region"))
        if region == UNKNOWN_REGION:
            stats["unknown_region"] += 1

        status: str = str(row.get("status", "")).strip().lower()
        if status not in STATUSES:
            stats["unknown_status"] += 1
            status = "unknown"

        rows[vacancy_id] = (
            vacancy_id,
            optional_int(row.get("employer_id")),
            str(row.get("title") or "").strip(),
            normalize_category(row.get("category")),
            region,
            salary_min,
            salary_max,
            "RUB" if salary_min is not None else None,
            "unknown",
            status,
            published,
            parse_date(row.get("closed_at")),
            "batch1",
        )

    for row in batch2:
        vacancy_id = optional_int(row.get("vacancy_id"))
        published = parse_date(row.get("published_at"))
        if vacancy_id is None or published is None:
            stats["dropped_invalid_vacancy"] += 1
            continue
        if published > as_of:
            stats["dropped_published_in_future"] += 1
            continue

        salary_obj: object = row.get("salary")
        salary: dict[str, Any] = (
            cast(dict[str, Any], salary_obj) if isinstance(salary_obj, dict) else {}
        )
        salary_min, salary_max = parse_salary_v2(salary_obj)
        if (salary_min, salary_max) == (None, None) and salary.get("min") is not None:
            stats["invalid_salary_nulled"] += 1

        region = normalize_region(row.get("region"))
        if region == UNKNOWN_REGION:
            stats["unknown_region"] += 1

        status = str(row.get("status", "")).strip().lower()
        if status not in STATUSES:
            stats["unknown_status"] += 1
            status = "unknown"

        work_format: str = str(row.get("work_format", "")).strip().lower()
        if work_format not in WORK_FORMATS:
            work_format = "unknown"

        rows[vacancy_id] = (
            vacancy_id,
            optional_int(row.get("employer_id")),
            str(row.get("title") or "").strip(),
            normalize_category(row.get("category")),
            region,
            salary_min,
            salary_max,
            str(salary.get("currency") or "") or None,
            work_format,
            status,
            published,
            parse_date(row.get("closed_at")),
            "batch2",
        )

    log.info("вакансии: %d строк после объединения, статистика %s", len(rows), dict(stats))
    return list(rows.values()), dict(stats)


def build_candidates(
    candidates: list[dict[str, Any]],
    as_of: date,
) -> tuple[list[CandidateRow], list[ResumeRow], dict[str, int]]:
    """Готовит публичную таблицу кандидатов и отдельную таблицу резюме (R8).

    Args:
        candidates: строки ``candidates.csv`` с ПДн (ФИО, телефон, e-mail,
            свободный текст).
        as_of: дата среза; регистрация позже неё считается ошибкой и запись
            отбрасывается.

    Returns:
        Три значения:

        * ``public_rows`` — ``CandidateRow`` только с ``candidate_id``,
          ``city`` и ``registered_at``; сюда не попадает ни одно поле ПДн;
        * ``resume_rows`` — ``ResumeRow`` с обезличенным текстом
          (``[phone]``/``[email]``) для внутренних задач; в витрины не идёт;
        * ``stats`` — ``dropped_invalid_candidate``, ``dropped_invalid_date``,
          ``dropped_registered_in_future``, ``resume_masked`` (сколько резюме
          реально изменилось при маскировании).

    Side effects:
        Логирует число публичных строк, резюме и обезличенных текстов.

    Note:
        Резюме с пустым текстом не создают строку: пустая строка не нужна ни
        для анализа, ни для будущего LLM-обогащения.
    """
    stats: Counter[str] = Counter()
    public_rows: list[CandidateRow] = []
    resume_rows: list[ResumeRow] = []

    for row in candidates:
        candidate_id: int | None = optional_int(row.get("candidate_id"))
        if candidate_id is None:
            stats["dropped_invalid_candidate"] += 1
            continue

        city: str = " ".join(str(row.get("city") or "").split()).strip() or UNKNOWN_REGION
        registered: date | None = parse_date(row.get("registered_at"))
        if registered is None:
            stats["dropped_invalid_date"] += 1
            continue
        if registered > as_of:
            stats["dropped_registered_in_future"] += 1
            continue

        public_rows.append((candidate_id, city, registered))

        resume: str = str(row.get("resume_text") or "").strip()
        if resume:
            masked: str = scrub_text(resume)
            if masked != resume:
                stats["resume_masked"] += 1
            resume_rows.append((candidate_id, masked))

    log.info(
        "кандидаты: %d публичных строк, %d резюме (обезличено %d), статистика %s",
        len(public_rows),
        len(resume_rows),
        stats["resume_masked"],
        dict(stats),
    )
    return public_rows, resume_rows, dict(stats)
