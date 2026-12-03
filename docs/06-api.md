# Этап 6. API и витрины

Запуск: `uv run python -m hireflow serve` → `http://127.0.0.1:8000/docs`
(OpenAPI-схема генерируется FastAPI).

API читает только витрины `mart_*` и отдаёт агрегаты. Параметры проверяются по
фактическим значениям в витрине; неизвестное значение → `400` с полем `allowed`.

## `GET /health`

```json
{"status":"ok","as_of":"2026-10-19","marts":{"mart_funnel":35,"mart_time_to_hire":7,"mart_dropoff":216,"mart_vacancy_close":7}}
```

## `GET /funnel?category=Разработка`

Единица — отклик. `share_of_applications` — доля от всех откликов категории,
`step_conversion` — доля перешедших с предыдущей стадии. Для первой стадии
`step_conversion = null`.

```json
{"unit":"application","rows":[
  {"category":"Разработка","stage":"response","stage_idx":0,"applications":550,"applications_reached":550,"share_of_applications":1.0,"step_conversion":null},
  {"category":"Разработка","stage":"viewed","stage_idx":1,"applications":550,"applications_reached":369,"share_of_applications":0.6709,"step_conversion":0.6709},
  {"category":"Разработка","stage":"interview","stage_idx":2,"applications":550,"applications_reached":129,"share_of_applications":0.2345,"step_conversion":0.3496},
  {"category":"Разработка","stage":"offer","stage_idx":3,"applications":550,"applications_reached":85,"share_of_applications":0.1545,"step_conversion":0.6589},
  {"category":"Разработка","stage":"hired","stage_idx":4,"applications":550,"applications_reached":74,"share_of_applications":0.1345,"step_conversion":0.8706}
]}
```

Без параметра возвращаются все 7 категорий × 5 стадий = 35 строк.

## `GET /time-to-hire?category=Продажи`

Единица — день. База — только нанятые отклики (`hired_at` заполнен); открытые
воронки в знаменатель не попадают. `applications.hired_at` берётся из
`stage_history` (дата стадии `hired`), а не из текущей стадии.

```json
{"unit":"day","base":"нанятые отклики (hired_at заполнен)","rows":[
  {"category":"Разработка","hired_count":74,"median_days":28.5,"avg_days":28.0}
]}
```

## `GET /dropoff?region=Москва&category=Разработка`

Единица — отклик. `lost` — сколько откликов не прошло переход,
`loss_share = lost / reached_from`, `loss_rank = 1` — худший переход в разрезе.

```json
{"unit":"application","rows":[
  {"region":"Москва","category":"Разработка","from_stage":"viewed","to_stage":"interview","reached_from":142,"reached_to":44,"lost":98,"loss_share":0.6901,"loss_rank":1},
  {"region":"Москва","category":"Разработка","from_stage":"response","to_stage":"viewed","reached_from":194,"reached_to":142,"lost":52,"loss_share":0.268,"loss_rank":2}
]}
```

Без фильтров — 216 строк (54 пары регион × категория × 4 перехода).

## `GET /vacancy-close?category=Продажи`

Единица — день от `published_at` до `closed_at`; только вакансии с `closed_at`.
Отвечает на вопрос HR-директора.

```json
{"unit":"day","base":"закрытые вакансии (closed_at заполнен)","rows":[
  {"category":"Продажи","closed_vacancies":71,"median_days":25.0,"avg_days":28.6}
]}
```

## Ошибки

```bash
curl -s 'http://127.0.0.1:8000/funnel?category=Nope'
```

```json
{"detail":{"error":"неизвестное значение параметра category","allowed":["HR","Логистика","Маркетинг","Поддержка","Продажи","Производство","Разработка"]}}
```

Код 400. Если витрины не построены — 503 с текстом «сначала выполните
`python -m hireflow run`».

## Определения, зафиксированные в витринах

| Витрина | Период | По какой дате | Открытые воронки |
|---|---|---|---|
| `mart_funnel` | всё время до среза | `stage_history.changed_at` | входят в знаменатель: отклик был, дальше не дошёл |
| `mart_time_to_hire` | всё время до среза | `applied_at` → дата стадии `hired` | не входят: нет `hired_at` |
| `mart_dropoff` | всё время до среза | `stage_history` | входят в потери на своих стадиях |
| `mart_vacancy_close` | всё время до среза | `published_at` → `closed_at` | не применимо: только закрытые вакансии |
