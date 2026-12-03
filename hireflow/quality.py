"""Профилирование сырых источников до очистки.

Модуль решает задачу «сначала измерить, потом чистить»: до применения
правил считает по каждому источнику долю пропусков, дубли, нарушения
ссылочной целостности и аномалии. Отчёт сохраняется пайплайном в
``reports/profile.json`` и печатается краткой сводкой в лог.

Зачем отдельный модуль, а не проверки внутри загрузки:

* профиль нужен как артефакт для преподавателя и для сравнения «до/после»;
* одни и те же числа не должны считаться дважды разными формулами —
  разбор дат и зарплат берётся из ``hireflow.normalize``;
* профилирование ничего не меняет и не пишет в БД, поэтому его безопасно
  запускать отдельной командой ``python -m hireflow profile``.

Структура отчёта (ключи верхнего уровня):

``as_of``
    дата среза, на которую оценена «будущность» дат;
``row_counts``
    сколько строк извлечено из каждого источника;
``sources``
    по источнику: ``rows``, ``missing`` по полям, ``duplicates``;
``referential_integrity``
    отклики без вакансии/кандидата и вакансии без работодателя;
``anomalies``
    невалидная зарплата, даты в будущем, инверсии истории, ПДн в резюме;
``region_variants``
    все варианты написания региона с частотой;
``employer_regions``
    регионы компаний для контекста.

Модуль только читает ``ExtractResult`` и ``as_of``; возвращает обычный
``dict``, пригодный для ``json.dumps``.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import date
from typing import Any, cast

from .extract import ExtractResult
from .normalize import parse_date, parse_salary_v1, parse_salary_v2
from .pii import pii_kinds

log: logging.Logger = logging.getLogger(__name__)


def _share(part: int, total: int) -> float:
    """Считает долю с округлением до четырёх знаков.

    Args:
        part: числитель (например, число пропусков).
        total: знаменатель (число строк источника).

    Returns:
        ``part / total``, округлённое до 4 знаков; ``0.0`` при ``total == 0``,
        чтобы не делить на ноль на пустом источнике.
    """
    return round(part / total, 4) if total else 0.0


def _missing(rows: list[dict[str, Any]], field: str) -> int:
    """Считает строки, где поле пустое или отсутствует.

    Args:
        rows: записи одного источника.
        field: имя проверяемого поля.

    Returns:
        Число записей, у которых значение поля после ``str().strip()`` пустое.
        ``None`` и отсутствующий ключ считаются пропуском.
    """
    return sum(1 for row in rows if not str(row.get(field) or "").strip())


def _missing_report(rows: list[dict[str, Any]], fields: list[str]) -> dict[str, dict[str, Any]]:
    """Строит блок «пропуски по полям» для одного источника.

    Args:
        rows: записи источника.
        fields: список полей, которые важны для вопросов заказчиков.

    Returns:
        Словарь ``{field: {"missing": int, "share": float}}``; доля считается
        от общего числа строк источника.
    """
    total: int = len(rows)
    report: dict[str, dict[str, Any]] = {}
    for field in fields:
        missing: int = _missing(rows, field)
        report[field] = {"missing": missing, "share": _share(missing, total)}
    return report


def _dups(values: list[str]) -> dict[str, int]:
    """Считает повторяющиеся значения идентификатора.

    Args:
        values: список id в строковом виде (длина — число строк источника).

    Returns:
        ``{"duplicate_values": сколько id встречается больше одного раза,
        "extra_rows": сколько лишних строк дают эти повторы}``.
        Для чистых данных оба числа равны нулю.
    """
    counter: Counter[str] = Counter(values)
    duplicated: dict[str, int] = {key: count for key, count in counter.items() if count > 1}
    return {
        "duplicate_values": len(duplicated),
        "extra_rows": sum(count - 1 for count in duplicated.values()),
    }


def profile(extracted: ExtractResult, as_of: date) -> dict[str, Any]:
    """Считает полный профиль качества по всем пяти источникам.

    Args:
        extracted: результат извлечения (списки ``dict`` по источникам).
        as_of: дата среза; относительно неё определяются «будущие» даты.

    Returns:
        Словарь с ключами ``as_of``, ``row_counts``, ``extract_errors``,
        ``sources``, ``referential_integrity``, ``anomalies``,
        ``region_variants``, ``employer_regions``. Значения — только числа,
        строки и списки, поэтому результат сразу пишется в JSON.

    Side effects:
        Ничего не пишет в БД и не логирует; логирование делает
        ``log_summary`` отдельно, чтобы профиль можно было получить молча.

    Note:
        Профиль считается по сырым данным, до дедупликации и отбрасывания:
        его задача — показать масштаб проблем, а не исправить их.
    """
    employers: list[dict[str, Any]] = extracted.employers
    v1: list[dict[str, Any]] = extracted.vacancies_batch1
    v2: list[dict[str, Any]] = extracted.vacancies_batch2
    candidates: list[dict[str, Any]] = extracted.candidates
    applications: list[dict[str, Any]] = extracted.applications

    employer_region: Counter[str] = Counter(str(e.get("region", "")).strip() for e in employers)
    raw_regions: Counter[str] = Counter(str(v.get("region", "")).strip() for v in v1)
    raw_regions.update(str(v.get("region", "")).strip() for v in v2)

    salary_invalid: int = 0
    row: dict[str, Any]
    for row in v1:
        salary_text: str = str(row.get("salary_range") or "").strip()
        if not salary_text:
            continue
        salary_min: int | None
        salary_max: int | None
        salary_min, salary_max = parse_salary_v1(salary_text)
        if (salary_min, salary_max) == (None, None):
            salary_invalid += 1
    for row in v2:
        salary_obj: object = row.get("salary")
        salary: dict[str, Any] = (
            cast(dict[str, Any], salary_obj) if isinstance(salary_obj, dict) else {}
        )
        salary_min, salary_max = parse_salary_v2(salary_obj)
        if (salary_min, salary_max) == (None, None) and salary.get("min") is not None:
            salary_invalid += 1

    future_published: int = 0
    for row in v1 + v2:
        published: date = parse_date(row.get("published_at")) or as_of
        if published > as_of:
            future_published += 1

    vac_ids: set[str] = {str(r.get("vacancy_id")) for r in v1} | {
        str(r.get("vacancy_id")) for r in v2
    }
    cand_ids: set[str] = {str(r.get("candidate_id")) for r in candidates}
    emp_ids: set[str] = {str(r.get("employer_id")) for r in employers}

    dangling_vacancy: int = sum(1 for a in applications if str(a.get("vacancy_id")) not in vac_ids)
    dangling_candidate: int = sum(
        1 for a in applications if str(a.get("candidate_id")) not in cand_ids
    )
    dangling_employer: int = sum(1 for r in v1 + v2 if str(r.get("employer_id")) not in emp_ids)

    history_inverted: int = 0
    history_future: int = 0
    history_last_mismatch: int = 0
    for app in applications:
        applied: date | None = parse_date(app.get("applied_at"))
        history: list[Any] = app.get("stage_history") or []
        dates: list[date | None] = [parse_date(item.get("changed_at")) for item in history]
        if applied and any(changed and changed < applied for changed in dates):
            history_inverted += 1
        if any(changed and changed > as_of for changed in dates):
            history_future += 1
        if history and history[-1].get("stage") != app.get("stage"):
            history_last_mismatch += 1

    resume_pii: Counter[str] = Counter()
    for candidate in candidates:
        for kind in pii_kinds(str(candidate.get("resume_text") or "")):
            resume_pii[kind] += 1

    pairs: Counter[tuple[str, str, str]] = Counter(
        (str(a.get("candidate_id")), str(a.get("vacancy_id")), str(a.get("applied_at")))
        for a in applications
    )

    report: dict[str, Any] = {
        "as_of": as_of.isoformat(),
        "row_counts": extracted.row_counts(),
        "extract_errors": extracted.errors,
        "sources": {
            "employers": {
                "rows": len(employers),
                "missing": _missing_report(
                    employers, ["name", "industry", "region", "size_category"]
                ),
                "duplicates": _dups([str(r.get("employer_id")) for r in employers]),
            },
            "vacancies_batch1": {
                "rows": len(v1),
                "missing": _missing_report(
                    v1,
                    [
                        "employer_id",
                        "title",
                        "category",
                        "region",
                        "salary_range",
                        "status",
                        "published_at",
                        "closed_at",
                    ],
                ),
                "duplicates": _dups([str(r.get("vacancy_id")) for r in v1]),
                "distinct_regions": len({str(r.get("region", "")).strip() for r in v1}),
            },
            "vacancies_batch2": {
                "rows": len(v2),
                "missing": {
                    field: _share(sum(1 for r in v2 if not r.get(field)), len(v2))
                    for field in (
                        "employer_id",
                        "title",
                        "category",
                        "region",
                        "status",
                        "published_at",
                        "closed_at",
                    )
                },
                "duplicates": _dups([str(r.get("vacancy_id")) for r in v2]),
                "batch_overlap_ids": sorted(
                    {str(r.get("vacancy_id")) for r in v1}
                    & {str(r.get("vacancy_id")) for r in v2},
                    key=int,
                ),
            },
            "candidates": {
                "rows": len(candidates),
                "missing": _missing_report(
                    candidates, ["full_name", "phone", "email", "city", "resume_text"]
                ),
                "duplicates": _dups([str(r.get("candidate_id")) for r in candidates]),
            },
            "applications": {
                "rows": len(applications),
                "missing": {
                    field: _share(sum(1 for r in applications if not r.get(field)), len(applications))
                    for field in (
                        "candidate_id",
                        "vacancy_id",
                        "applied_at",
                        "stage",
                        "stage_history",
                        "source",
                    )
                },
                "duplicates": _dups([str(r.get("application_id")) for r in applications]),
                "duplicate_application_tuples": {
                    "groups": sum(1 for count in pairs.values() if count > 1),
                    "extra_rows": sum(count - 1 for count in pairs.values() if count > 1),
                },
            },
        },
        "referential_integrity": {
            "applications_missing_vacancy": dangling_vacancy,
            "applications_missing_candidate": dangling_candidate,
            "vacancies_missing_employer": dangling_employer,
        },
        "anomalies": {
            "invalid_salary": salary_invalid,
            "published_in_future": future_published,
            "history_changed_before_applied": history_inverted,
            "history_changed_in_future": history_future,
            "history_last_stage_mismatch": history_last_mismatch,
            "resume_text_with_email": resume_pii.get("email", 0),
            "resume_text_with_phone": resume_pii.get("phone", 0),
        },
        "region_variants": [
            {"region": key, "rows": count} for key, count in raw_regions.most_common()
        ],
        "employer_regions": dict(employer_region),
    }
    return report


def log_summary(report: dict[str, Any]) -> None:
    """Пишет краткую сводку профиля в лог уровня INFO.

    Args:
        report: результат ``profile``.

    Returns:
        ``None``.

    Side effects:
        Четыре строки лога: объёмы, аномалии, ссылочная целостность и число
        вариантов региона. Полный отчёт при этом уже сохранён в JSON — лог
        нужен, чтобы человек увидел главное, не открывая файл.
    """
    log.info("профиль: строки %s", report["row_counts"])
    log.info("профиль: аномалии %s", report["anomalies"])
    log.info("профиль: ссылочная целостность %s", report["referential_integrity"])
    log.info("профиль: вариантов региона %d", len(report["region_variants"]))


def dumps(report: dict[str, Any]) -> str:
    """Сериализует отчёт профиля в JSON для файла или вывода.

    Args:
        report: результат ``profile``.

    Returns:
        JSON-строка с отступами, без экранирования кириллицы; ``date`` и
        прочие нестандартные типы приводятся к строке через ``default=str``.

    Note:
        Функция оставлена публичной: ею пользуются и CLI, и внешние проверки
        без повторной настройки ``json.dumps``.
    """
    return json.dumps(report, ensure_ascii=False, indent=2, default=str)
