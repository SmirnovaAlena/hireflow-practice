# Этап 2. Логическая модель и SQL по сырым данным

## ER-модель

```mermaid
erDiagram
    EMPLOYERS ||--o{ VACANCIES : "employer_id"
    VACANCIES ||--o{ APPLICATIONS : "vacancy_id"
    CANDIDATES ||--o{ APPLICATIONS : "candidate_id"

    EMPLOYERS {
        bigint employer_id PK
        text name
        text industry
        text region
        text size_category
    }
    VACANCIES {
        bigint vacancy_id PK
        bigint employer_id FK
        text title
        text category
        text region
        bigint salary_min
        bigint salary_max
        text currency
        text work_format
        text status
        date published_at
        date closed_at
        text source_batch
    }
    CANDIDATES {
        bigint candidate_id PK
        text city
        date registered_at
    }
    APPLICATIONS {
        bigint application_id PK
        bigint candidate_id FK
        bigint vacancy_id FK
        date applied_at
        text stage
        int reached_stage_idx
        date hired_at
        text source
    }
```

`vacancies` — объединение `vacancies_batch1.csv` и `vacancies_batch2.json` по
`vacancy_id`; четыре пересекающихся id (1200, 1244, 1261, 1307) слиты, побеждает
вторая партия. `candidates` в аналитическом слое не содержит ПДн; обезличенный
текст резюме — отдельная таблица `candidate_resumes`.

Сырые источники сохраняют исходную форму: в `vacancies_batch2` зарплата — объект
`{min, max, currency}`, `work_format` есть только там; `applications.jsonl` —
одна строка на отклик, история стадий — массив.

## SQL по сырым данным (схема `raw`)

Схема `raw` — все поля `TEXT`, обе партии вакансий объединены как есть, без
дедупликации. Запросы выполняет `python -m hireflow raw-compare`; полный вывод
пишется в `reports/raw_vs_clean.json`.

### Q1. Срок закрытия по категориям (вопрос HR)

```sql
SELECT category,
       count(*) AS closed_vacancies,
       round(avg(date_diff('day', CAST(published_at AS DATE), CAST(closed_at AS DATE))), 1) AS avg_days
FROM raw.raw_vacancies
WHERE closed_at <> ''
GROUP BY 1 ORDER BY 1;
```

### Q2. Отклики по категориям и текущей стадии (вопрос PM)

```sql
SELECT v.category, a.stage, count(*) AS applications
FROM raw.raw_applications a
JOIN raw.raw_vacancies v USING (vacancy_id)
WHERE a.stage <> 'rejected'
GROUP BY 1, 2 ORDER BY 1, 2;
```

### Q3. Где расходятся числа откликов на вакансию (вопрос поддержки)

```sql
SELECT vacancy_id,
       count(*) AS raw_applications,
       count(DISTINCT candidate_id) AS distinct_candidates,
       count(*) - count(DISTINCT candidate_id) AS excess
FROM raw.raw_applications
GROUP BY 1
HAVING count(*) > count(DISTINCT candidate_id)
ORDER BY excess DESC, raw_applications DESC;
```

### Q4. Ссылочная целостность до очистки

```sql
SELECT
    (SELECT count(*) FROM raw.raw_applications a
     WHERE NOT EXISTS (SELECT 1 FROM raw.raw_vacancies v WHERE v.vacancy_id = a.vacancy_id))
        AS applications_missing_vacancy,
    (SELECT count(*) FROM raw.raw_applications a
     WHERE NOT EXISTS (SELECT 1 FROM raw.raw_candidates c WHERE c.candidate_id = a.candidate_id))
        AS applications_missing_candidate;
```

## Результаты на сырых данных

| Запрос | Результат |
|---|---|
| Q1 | 7 категорий; например, «Разработка»: 140 закрытых вакансий, средний срок 49.7 дня; «Логистика»: 39, 21.3 дня |
| Q2 | 1539 строк откликов до фильтра `rejected`; «Разработка» — крупнейшая категория |
| Q3 | 10 вакансий с лишними строками; худшая — `1103`: 5 строк при 3 уникальных кандидатах |
| Q4 | 15 откликов без вакансии, 14 без кандидата |

Сырой итог: 1539 откликов, 1495 уникальных троек `(candidate_id, vacancy_id,
applied_at)`. После очистки — 1461 (см. `docs/04-raw-vs-clean.md`).
