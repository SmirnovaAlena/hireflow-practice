"""Очистка откликов: дедупликация, ссылки, даты, воронка (R5–R7, R9).

Модуль вынесен из ``hireflow.transform``: вакансии и кандидаты — это
справочники, а отклик — факт события, у которого свои правила и свои
счётчики. Разделение держит файлы меньше 400 строк и позволяет читать
правила отклика отдельно.

Правила:

====  =====================================================================
R5    дедупликация по полному набору полей
      ``(candidate_id, vacancy_id, applied_at, stage, stage_history, source)``;
      остаётся строка с минимальным ``application_id``;
R6    отклик с «висячей» ссылкой на вакансию или кандидата отбрасывается;
R7    ``changed_at`` раньше ``applied_at`` или позже даты среза — отклик
      отбрасывается;
R9    ``reached_stage_idx`` — максимальный индекс стадии воронки в истории;
      терминальная ``rejected`` воронку вперёд не двигает.
====  =====================================================================

Порядок важен: сначала снимаются точные дубли (R5), затем проверяются
ссылки (R6) и даты истории (R7). Каждая отброшенная строка попадает ровно в
один счётчик, поэтому причины складываются: ``1539 − 44 − 5 − 15 − 14 =
1461``.

История стадий сортируется по дате: источник не гарантирует порядок, а
``reached_stage_idx`` и ``hired_at`` считаются по последнему элементу.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import date
from typing import Any, TypeAlias, cast

from .normalize import KNOWN_STAGES, SOURCES, STAGE_INDEX, optional_int, parse_date

log: logging.Logger = logging.getLogger(__name__)

# Одна запись истории стадий: стадия и дата её смены.
HistoryEntry: TypeAlias = dict[str, Any]

# Отклик после очистки: application_id, candidate_id, vacancy_id, applied_at,
# stage, reached_stage_idx, hired_at, source.
ApplicationRow: TypeAlias = tuple[int, int, int, date, str, int, date | None, str]

# Ключ дедупликации: все поля, кроме application_id.
DedupKey: TypeAlias = tuple[int, int, str, str, str, str]


def _parse_history(raw_history: object) -> list[HistoryEntry] | None:
    """Проверяет историю стадий отклика и сортирует её по дате.

    Args:
        raw_history: значение поля ``stage_history`` из JSONL.

    Returns:
        Список ``{"stage": str, "changed_at": date}``, отсортированный по
        дате, либо ``None``, если история пуста, не является списком или
        содержит неизвестную стадию/битую дату. ``None`` означает, что отклик
        нельзя положить в воронку, и вызывающий код его отбрасывает.

    Note:
        Сортировка по дате нужна, потому что источник не гарантирует порядок,
        а ``reached_stage_idx`` и ``hired_at`` считаются по последнему
        элементу.
    """
    if not isinstance(raw_history, list) or not raw_history:
        return None

    parsed: list[HistoryEntry] = []
    for raw_item in raw_history:
        if not isinstance(raw_item, dict):
            return None
        item: dict[str, Any] = cast(dict[str, Any], raw_item)
        stage: str = str(item.get("stage") or "").strip().lower()
        changed: date | None = parse_date(item.get("changed_at"))
        if stage not in KNOWN_STAGES or changed is None:
            return None
        parsed.append({"stage": stage, "changed_at": changed})

    parsed.sort(key=lambda entry: entry["changed_at"])
    return parsed


def build_applications(
    applications: list[dict[str, Any]],
    vacancy_ids: set[int],
    candidate_ids: set[int],
    as_of: date,
) -> tuple[list[ApplicationRow], dict[str, int]]:
    """Очищает отклики по правилам R5–R7 и R9.

    Шаги:

    1. проверяются обязательные поля и типы;
    2. история стадий валидируется и сортируется (``_parse_history``);
    3. отбрасываются отклики в будущем и с датами истории вне
       ``[applied_at, as_of]`` (R7);
    4. снимаются точные дубли по ``DedupKey`` (R5);
    5. отбрасываются «висячие» ссылки на вакансию/кандидата (R6);
    6. считается ``reached_stage_idx`` и ``hired_at`` (R9).

    Args:
        applications: строки ``applications.jsonl`` (по объекту на строку).
        vacancy_ids: id вакансий, оставшихся после слияния партий.
        candidate_ids: id кандидатов, прошедших очистку.
        as_of: дата среза; всё позже неё — ошибка выгрузки.

    Returns:
        Пара ``(rows, stats)``: ``ApplicationRow``, отсортированные по
        ``application_id``, и счётчики причин отбрасывания:
        ``dropped_invalid_record``, ``dropped_missing_history``,
        ``dropped_applied_in_future``, ``dropped_history_in_future``,
        ``dropped_history_before_applied``,
        ``duplicate_applications_dropped``, ``dropped_dangling_vacancy``,
        ``dropped_dangling_candidate``.

    Side effects:
        Логирует число оставшихся откликов и статистику.

    Note:
        Дубли определяются сравнением всех полей, кроме ``application_id``,
        включая сериализованную историю: две записи с одинаковыми видимыми
        полями, но разной историей, не считаются дублем.
    """
    stats: Counter[str] = Counter()
    seen: dict[DedupKey, ApplicationRow] = {}

    for row in applications:
        application_id: int | None = optional_int(row.get("application_id"))
        candidate_id: int | None = optional_int(row.get("candidate_id"))
        vacancy_id: int | None = optional_int(row.get("vacancy_id"))
        applied: date | None = parse_date(row.get("applied_at"))
        if (
            application_id is None
            or candidate_id is None
            or vacancy_id is None
            or applied is None
        ):
            stats["dropped_invalid_record"] += 1
            continue

        history: list[HistoryEntry] | None = _parse_history(row.get("stage_history"))
        if history is None:
            stats["dropped_missing_history"] += 1
            continue
        if applied > as_of:
            stats["dropped_applied_in_future"] += 1
            continue
        if any(entry["changed_at"] > as_of for entry in history):
            stats["dropped_history_in_future"] += 1
            continue
        if any(entry["changed_at"] < applied for entry in history):
            stats["dropped_history_before_applied"] += 1
            continue

        stage: str = str(row.get("stage") or "").strip().lower()
        source: str = str(row.get("source") or "").strip().lower()
        key: DedupKey = (
            candidate_id,
            vacancy_id,
            applied.isoformat(),
            stage,
            json.dumps(history, sort_keys=True, default=str),
            source,
        )
        if key in seen:
            stats["duplicate_applications_dropped"] += 1
            continue
        if vacancy_id not in vacancy_ids:
            stats["dropped_dangling_vacancy"] += 1
            continue
        if candidate_id not in candidate_ids:
            stats["dropped_dangling_candidate"] += 1
            continue

        reached: int = max(
            (STAGE_INDEX[entry["stage"]] for entry in history if entry["stage"] in STAGE_INDEX),
            default=0,
        )
        hired_at: date | None = next(
            (entry["changed_at"] for entry in history if entry["stage"] == "hired"),
            None,
        )
        record: ApplicationRow = (
            application_id,
            candidate_id,
            vacancy_id,
            applied,
            stage if stage in KNOWN_STAGES else "unknown",
            reached,
            hired_at,
            source if source in SOURCES else "unknown",
        )
        seen[key] = record

    log.info("отклики: %d строк после очистки, статистика %s", len(seen), dict(stats))
    ordered: list[ApplicationRow] = sorted(seen.values(), key=lambda row: row[0])
    return ordered, dict(stats)
