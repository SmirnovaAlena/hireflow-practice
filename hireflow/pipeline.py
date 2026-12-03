"""Оркестрация пайплайна: extract → profile → transform → load → marts.

Одна функция ``run`` выполняет полный прогон и возвращает сводку, одна
``profile_only`` — только профилирование. Порядок шагов важен:

1. **извлечение** — пять файлов читаются как есть;
2. **профилирование** — качество сырья измеряется и сохраняется в
   ``reports/profile.json`` до любых изменений;
3. **преобразование** — правила R1–R9 дают кортежи для загрузки;
4. **загрузка** — таблицы пересоздаются в одной транзакции (идемпотентно);
5. **витрины** — четыре агрегата строятся SQL-запросами;
6. **сводка** — числа таблиц и витрин пишутся в ``run_summary.json``.

Почему всё в одном модуле: шаги связаны данными (преобразование получает
результат извлечения, витрины — результат загрузки), и разносить их по
командам значило бы давать студенту возможность запустить половину
пайплайна и получить несогласованные числа.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, TypeAlias, cast

import duckdb

from . import extract, marts, quality, transform, warehouse
from .applications import ApplicationRow, build_applications
from .config import Settings
from .normalize import normalize_region

log: logging.Logger = logging.getLogger(__name__)

# Сводка прогона: числа строк, статистика очистки, пути к артефактам.
RunSummary: TypeAlias = dict[str, Any]


def _write(path: Path, payload: dict[str, Any]) -> None:
    """Сохраняет словарь в JSON-файл в человекочитаемом виде.

    Args:
        path: целевой файл; родительский каталог должен существовать
            (его создаёт ``Settings.ensure_dirs``).
        payload: данные для сериализации; ``date`` и прочие не-``JSON``
            типы приводятся к строке.

    Returns:
        ``None``.

    Side effects:
        Перезаписывает файл целиком, кодировка UTF-8, отступ 2, кириллица не
        экранируется.
    """
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def run(settings: Settings) -> RunSummary:
    """Выполняет полный пайплайн и возвращает сводку прогона.

    Args:
        settings: настройки проекта (пути, дата среза, уровень лога уже
            применён вызывающим кодом).

    Returns:
        Словарь ``RunSummary``: ``as_of``, ``db_path``, ``extracted``,
        ``profile_report``, ``transform_stats``, ``tables``, ``marts``.
        Одновременно записывается в ``reports/run_summary.json``.

    Raises:
        FileNotFoundError: отсутствует один из пяти исходных файлов; текст
            ошибки содержит путь.
        ValueError: в настройках неверный формат даты/числа (см.
            ``Settings.from_env``).

    Side effects:
        Создаёт каталоги ``reports`` и родителя БД; пишет ``profile.json`` и
        ``run_summary.json``; пересоздаёт таблицы и витрины в DuckDB. При
        ошибке в загрузке или построении витрин срабатывает ``ROLLBACK``.

    Note:
        Повторный запуск безопасен: строки не задваиваются, витрины
        пересчитываются, отчёты перезаписываются.
    """
    settings.ensure_dirs()

    extracted: extract.ExtractResult = extract.load_all(settings)
    profile: dict[str, Any] = quality.profile(extracted, settings.as_of)
    quality.log_summary(profile)
    _write(settings.reports_dir / "profile.json", profile)

    vacancies: list[transform.VacancyRow]
    vacancy_stats: dict[str, int]
    vacancies, vacancy_stats = transform.build_vacancies(
        extracted.vacancies_batch1,
        extracted.vacancies_batch2,
        settings.as_of,
    )

    candidates: list[transform.CandidateRow]
    resumes: list[transform.ResumeRow]
    candidate_stats: dict[str, int]
    candidates, resumes, candidate_stats = transform.build_candidates(
        extracted.candidates, settings.as_of
    )

    vacancy_ids: set[int] = {row[0] for row in vacancies}
    candidate_ids: set[int] = {row[0] for row in candidates}
    application_rows: list[ApplicationRow]
    application_stats: dict[str, int]
    application_rows, application_stats = build_applications(
        extracted.applications, vacancy_ids, candidate_ids, settings.as_of
    )

    employers: list[tuple[object, ...]] = [
        (
            int(row["employer_id"]),
            str(row.get("name") or ""),
            str(row.get("industry") or ""),
            normalize_region(row.get("region")),
            str(row.get("size_category") or ""),
        )
        for row in extracted.employers
    ]

    connection: duckdb.DuckDBPyConnection | None = None
    mart_counts: dict[str, int]
    row_counts: dict[str, int]
    try:
        connection = warehouse.connect(settings.db_path)
        tables_payload: dict[str, list[tuple[object, ...]]] = cast(
            dict[str, list[tuple[object, ...]]],
            {
                "employers": employers,
                "vacancies": vacancies,
                "candidates": candidates,
                "candidate_resumes": resumes,
                "applications": application_rows,
            },
        )
        warehouse.replace_tables(connection, tables_payload)
        mart_counts = marts.build(connection)
        row_counts = warehouse.table_counts(connection)
    finally:
        if connection is not None:
            connection.close()

    summary: RunSummary = {
        "as_of": settings.as_of.isoformat(),
        "db_path": str(settings.db_path),
        "extracted": extracted.row_counts(),
        "profile_report": str(settings.reports_dir / "profile.json"),
        "transform_stats": {
            "vacancies": vacancy_stats,
            "candidates": candidate_stats,
            "applications": application_stats,
        },
        "tables": row_counts,
        "marts": mart_counts,
    }
    _write(settings.reports_dir / "run_summary.json", summary)
    log.info("готово: %s", summary["tables"])
    return summary


def profile_only(settings: Settings) -> dict[str, Any]:
    """Строит только профиль сырых данных и сохраняет его.

    Args:
        settings: настройки проекта.

    Returns:
        Отчёт профиля (см. ``hireflow.quality.profile``).

    Side effects:
        Создаёт ``reports`` при необходимости и перезаписывает
        ``reports/profile.json``. БД, таблицы и витрины не трогаются.

    Note:
        Удобно для быстрой проверки источников без полного прогона: команда
        ``python -m hireflow profile``.
    """
    settings.ensure_dirs()
    extracted: extract.ExtractResult = extract.load_all(settings)
    report: dict[str, Any] = quality.profile(extracted, settings.as_of)
    _write(settings.reports_dir / "profile.json", report)
    return report
