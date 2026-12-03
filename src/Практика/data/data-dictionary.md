# Каталог источников и словарь полей — кейс «HireFlow»

Пять источников, два формата (CSV и JSON/JSONL), пять сущностей. Ниже — поля,
типы и краткое описание. Формат намеренно не идентичен между источниками одной
природы (см. `vacancies_batch1.csv` и `vacancies_batch2.json`) — это часть
задачи, а не опечатка в документе.

Профилирование источников (пропуски, дубли, аномалии, ссылочная целостность) —
самостоятельная задача этапа 4 (см. `case-brief.md`, раздел 4). Здесь описан
только контракт полей, а не их фактическое качество.

---

## `employers.csv`

Справочник компаний-работодателей.

| Поле | Тип | Описание |
|---|---|---|
| `employer_id` | int | Первичный ключ |
| `name` | string | Название компании |
| `industry` | string | Отрасль (свободный текст из ограниченного набора) |
| `region` | string | Головной регион компании |
| `size_category` | string | `малый` / `средний` / `крупный` |

---

## `vacancies_batch1.csv`

Вакансии, выгруженные из «исторической» системы.

| Поле | Тип | Описание |
|---|---|---|
| `vacancy_id` | int | Первичный ключ |
| `employer_id` | int | Внешний ключ на `employers.employer_id` |
| `title` | string | Название вакансии |
| `category` | string | Категория (`Разработка`, `Продажи`, `Маркетинг`, `Логистика`, `Поддержка`, `HR`, `Производство`) |
| `region` | string | Регион вакансии (свободный текст, вводится вручную — качество ввода не гарантировано) |
| `salary_range` | string | Строка вида `"80000-120000"`, может быть пустой |
| `status` | string | `open` / `closed` / `archived` |
| `published_at` | date (YYYY-MM-DD) | Дата публикации |
| `closed_at` | date (YYYY-MM-DD) | Дата закрытия, может отсутствовать |

---

## `vacancies_batch2.json`

Вакансии за последний период, выгруженные из другой (более новой) системы.
Формат — JSON-массив объектов. Обратите внимание на структуру полей.

```json
{
  "vacancy_id": 1042,
  "employer_id": 17,
  "title": "Менеджер по продажам",
  "category": "Продажи",
  "region": "Санкт-Петербург",
  "salary": {"min": 70000, "max": 110000, "currency": "RUB"},
  "work_format": "office",
  "status": "open",
  "published_at": "2026-05-12",
  "closed_at": null
}
```

Поле `salary` здесь — не строка, а вложенный объект. Поле `work_format`
(`office` / `remote` / `hybrid`) в первой партии отсутствует вовсе.
`vacancy_id` во второй партии продолжает нумерацию первой, но не гарантированно
без пересечений.

---

## `candidates.csv`

Соискатели. **Содержит персональные данные** — обращаться в соответствии с
разделом 5 брифа.

| Поле | Тип | Описание |
|---|---|---|
| `candidate_id` | int | Первичный ключ |
| `full_name` | string | ФИО (ПДн) |
| `phone` | string | Телефон (ПДн), формат ввода не унифицирован |
| `email` | string | E-mail (ПДн), может отсутствовать |
| `city` | string | Город проживания |
| `resume_text` | string | Свободный текст о себе |
| `registered_at` | date (YYYY-MM-DD) | Дата регистрации в сервисе |

---

## `applications.jsonl`

Отклики на вакансии. Формат — JSON Lines: один JSON-объект на строку файла.

```json
{"application_id": 5091, "candidate_id": 214, "vacancy_id": 1042, "applied_at": "2026-06-01", "stage": "interview", "stage_history": [{"stage": "response", "changed_at": "2026-06-01"}, {"stage": "viewed", "changed_at": "2026-06-03"}, {"stage": "interview", "changed_at": "2026-06-10"}], "source": "site"}
```

| Поле | Тип | Описание |
|---|---|---|
| `application_id` | int | Первичный ключ |
| `candidate_id` | int | Внешний ключ на `candidates.candidate_id` |
| `vacancy_id` | int | Внешний ключ на `vacancies.vacancy_id` (обе партии) |
| `applied_at` | date (YYYY-MM-DD) | Дата отклика |
| `stage` | string | Текущая стадия: `response` / `viewed` / `interview` / `offer` / `hired` / `rejected` |
| `stage_history` | array | История смены стадий, каждый элемент — `{stage, changed_at}` |
| `source` | string | Канал отклика: `site` / `mobile` / `referral` |

---

## Логическая модель (для ориентира)

```
employers 1───* vacancies (batch1 ∪ batch2) 1───* applications *───1 candidates
```

Ключи для соединения:
- `vacancies.employer_id` → `employers.employer_id`
- `applications.vacancy_id` → `vacancies.vacancy_id` (после объединения обеих партий)
- `applications.candidate_id` → `candidates.candidate_id`

Наличие всех строк по обе стороны связи не гарантировано — это часть задачи
контроля ссылочной целостности (раздел 4 брифа).
