"""Витрины: воронка, time-to-hire, точки отвала, срок закрытия вакансии.

Модуль — финальный слой аналитики. Каждая витрина создаётся SQL-запросом
поверх очищенных таблиц ``applications`` и ``vacancies`` и пересоздаётся
через ``CREATE OR REPLACE TABLE``, поэтому запуск идемпотентен.

Что считает каждая витрина и на каком основании:

``mart_funnel``
    конверсия по стадиям воронки в разрезе категории вакансии. Единица —
    отклик; ``applications_reached`` — сколько откликов дошли до стадии или
    дальше, ``share_of_applications`` — доля от всех откликов категории,
    ``step_conversion`` — доля перешедших с предыдущей стадии. Открытые
    воронки входят в знаменатель: отклик был, дальше не дошёл.
``mart_time_to_hire``
    медиана и среднее число дней от ``applied_at`` до даты стадии ``hired``.
    База — только нанятые отклики (``hired_at IS NOT NULL``), открытые
    воронки не попадают.
``mart_dropoff``
    потери между соседними стадиями в разрезе региона и категории.
    ``lost = reached_from - reached_to``, ``loss_share`` — доля потерянных
    от дошедших до первой стадии перехода, ``loss_rank = 1`` — худший
    переход в своей группе.
``mart_vacancy_close``
    срок закрытия вакансии в днях от ``published_at`` до ``closed_at``;
    только вакансии с датой закрытия.

Почему SQL, а не Python: правила видны в одном месте, их можно проверить
глазами и перенести на другой движок без переписывания логики.
"""

from __future__ import annotations

import logging
from typing import Any

import duckdb

log: logging.Logger = logging.getLogger(__name__)

# Воронка: для каждой пары (категория, стадия) считаем, сколько откликов
# достигли этой стадии. `lag` даёт предыдущую стадию для шаговой конверсии.
FUNNEL_SQL: str = """
CREATE OR REPLACE TABLE mart_funnel AS
WITH stages(stage, stage_idx) AS (
    VALUES ('response', 0), ('viewed', 1), ('interview', 2), ('offer', 3), ('hired', 4)
),
joined AS (
    SELECT v.category, a.application_id, a.reached_stage_idx
    FROM applications a JOIN vacancies v USING (vacancy_id)
),
totals AS (
    SELECT category, count(*) AS applications FROM joined GROUP BY 1
),
counts AS (
    SELECT j.category, s.stage, s.stage_idx,
           count(*) FILTER (WHERE j.reached_stage_idx >= s.stage_idx) AS applications_reached
    FROM joined j CROSS JOIN stages s
    GROUP BY 1, 2, 3
)
SELECT c.category,
       c.stage,
       c.stage_idx,
       t.applications,
       c.applications_reached,
       round(c.applications_reached::DOUBLE / t.applications, 4) AS share_of_applications,
       round(
           c.applications_reached::DOUBLE
           / nullif(lag(c.applications_reached) OVER (PARTITION BY c.category ORDER BY c.stage_idx), 0),
           4
       ) AS step_conversion
FROM counts c JOIN totals t USING (category)
ORDER BY c.category, c.stage_idx
"""

# Time-to-hire: медиана устойчива к выбросам, среднее оставлено для контекста.
TIME_TO_HIRE_SQL: str = """
CREATE OR REPLACE TABLE mart_time_to_hire AS
SELECT v.category,
       count(*) AS hired_count,
       round(median(date_diff('day', a.applied_at, a.hired_at)), 1) AS median_days,
       round(avg(date_diff('day', a.applied_at, a.hired_at)), 1) AS avg_days
FROM applications a JOIN vacancies v USING (vacancy_id)
WHERE a.hired_at IS NOT NULL
GROUP BY 1
ORDER BY 1
"""

# Точки отвала: четыре перехода воронки; `lost` считается по достигшим
# первой стадии перехода, а не по всем откликам.
DROPOFF_SQL: str = """
CREATE OR REPLACE TABLE mart_dropoff AS
WITH pairs(from_stage, to_stage, from_idx, to_idx) AS (
    VALUES ('response', 'viewed', 0, 1),
           ('viewed', 'interview', 1, 2),
           ('interview', 'offer', 2, 3),
           ('offer', 'hired', 3, 4)
),
joined AS (
    SELECT v.region, v.category, a.application_id, a.reached_stage_idx
    FROM applications a JOIN vacancies v USING (vacancy_id)
),
counts AS (
    SELECT j.region, j.category, p.from_stage, p.to_stage, p.from_idx, p.to_idx,
           count(*) FILTER (WHERE j.reached_stage_idx >= p.from_idx) AS reached_from,
           count(*) FILTER (WHERE j.reached_stage_idx >= p.to_idx) AS reached_to,
           count(*) FILTER (WHERE j.reached_stage_idx >= p.from_idx)
             - count(*) FILTER (WHERE j.reached_stage_idx >= p.to_idx) AS lost
    FROM joined j CROSS JOIN pairs p
    GROUP BY 1, 2, 3, 4, 5, 6
)
SELECT region,
       category,
       from_stage,
       to_stage,
       reached_from,
       reached_to,
       lost,
       round(lost::DOUBLE / nullif(reached_from, 0), 4) AS loss_share,
       rank() OVER (PARTITION BY region, category ORDER BY lost DESC) AS loss_rank
FROM counts
ORDER BY region, category, from_idx
"""

# Срок закрытия: только вакансии с closed_at; открытые не участвуют.
VACANCY_CLOSE_SQL: str = """
CREATE OR REPLACE TABLE mart_vacancy_close AS
SELECT category,
       count(*) AS closed_vacancies,
       round(median(date_diff('day', published_at, closed_at)), 1) AS median_days,
       round(avg(date_diff('day', published_at, closed_at)), 1) AS avg_days
FROM vacancies
WHERE closed_at IS NOT NULL
GROUP BY 1
ORDER BY 1
"""

# Имя витрины -> SQL. Порядок не важен: витрины независимы друг от друга.
MART_SQL: dict[str, str] = {
    "mart_funnel": FUNNEL_SQL,
    "mart_time_to_hire": TIME_TO_HIRE_SQL,
    "mart_dropoff": DROPOFF_SQL,
    "mart_vacancy_close": VACANCY_CLOSE_SQL,
}


def build(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Строит все четыре витрины в одной транзакции.

    Args:
        connection: открытое соединение DuckDB с очищенными таблицами
            ``applications`` и ``vacancies``.

    Returns:
        Словарь «имя витрины -> число строк» после построения. Числа
        используются в ``run_summary.json``, тестах и логе.

    Raises:
        Exception: ошибка любого SQL-запроса пробрасывается после
            ``ROLLBACK``; частично обновлённых витрин не остаётся.

    Side effects:
        ``CREATE OR REPLACE TABLE`` для каждой витрины; пишет в лог итоговые
        размеры.

    Note:
        Транзакция нужна, чтобы API не увидел момент, когда одна витрина уже
        новая, а другая ещё старая.
    """
    connection.execute("BEGIN TRANSACTION")
    try:
        for sql in MART_SQL.values():
            connection.execute(sql)
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise

    counts: dict[str, int] = {}
    for name in MART_SQL:
        row: tuple[Any, ...] | None = connection.execute(
            f"SELECT count(*) FROM {name}"
        ).fetchone()
        counts[name] = int(row[0]) if row is not None else 0
    log.info("витрины: %s", counts)
    return counts
