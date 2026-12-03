"""Тесты HTTP API: корректные ответы, агрегаты и обработка ошибок.

Тесты используют ``TestClient`` FastAPI, который ходит через настоящий ASGI
без запуска сетевого сервера. БД и витрины готовит fixture ``client``:
он зависит от ``summary``, а значит пайплайн уже выполнен.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from hireflow.api import app


@pytest.fixture(scope="module")
def client(settings: Any, summary: Any) -> TestClient:
    """Создаёт тестовый клиент после построения витрин.

    Args:
        settings: настройки (нужны как зависимость, чтобы пайплайн писал в
            временную БД).
        summary: сводка прогона; гарантирует, что витрины существуют.

    Returns:
        ``TestClient``, привязанный к приложению ``hireflow.api.app``.

    Note:
        Аргументы не используются напрямую — это осознанная зависимость от
        fixture ``summary``: без неё тесты API упали бы с 503.
    """
    return TestClient(app)


def test_health(client: TestClient) -> None:
    """Проверяет, что ``/health`` отвечает 200 и видит все витрины.

    Args:
        client: тестовый клиент.

    Note:
        ``mart_funnel`` обязан содержать 35 строк — это минимальный признак,
        что пайплайн отработал и API читает нужный файл.
    """
    response: Any = client.get("/health")
    assert response.status_code == 200
    payload: dict[str, Any] = response.json()
    assert payload["status"] == "ok"
    assert payload["marts"]["mart_funnel"] == 35


def test_funnel_all_and_filtered(client: TestClient) -> None:
    """Проверяет воронку целиком и с фильтром по категории.

    Args:
        client: тестовый клиент.

    Note:
        Без фильтра — 35 строк и ровно пять стадий. С фильтром — одна
        категория; первая стадия должна иметь
        ``applications_reached == applications``, иначе конверсия считается
        не от той базы.
    """
    everything: Any = client.get("/funnel")
    assert everything.status_code == 200
    rows: list[dict[str, Any]] = everything.json()["rows"]
    assert len(rows) == 35
    assert {row["stage"] for row in rows} == {
        "response",
        "viewed",
        "interview",
        "offer",
        "hired",
    }

    filtered: Any = client.get("/funnel", params={"category": "Разработка"})
    assert filtered.status_code == 200
    rows = filtered.json()["rows"]
    assert {row["category"] for row in rows} == {"Разработка"}
    assert rows[0]["applications_reached"] == rows[0]["applications"]


def test_time_to_hire_and_vacancy_close(client: TestClient) -> None:
    """Проверяет витрины сроков: time-to-hire и закрытие вакансии.

    Args:
        client: тестовый клиент.

    Note:
        В time-to-hire 7 категорий и неотрицательные медианы (день не может
        быть отрицательным). В закрытии вакансии фильтр по «Продажам» даёт
        ровно одну строку.
    """
    response: Any = client.get("/time-to-hire")
    assert response.status_code == 200
    rows: list[dict[str, Any]] = response.json()["rows"]
    assert len(rows) == 7
    assert all(row["median_days"] >= 0 for row in rows)

    close: Any = client.get("/vacancy-close", params={"category": "Продажи"})
    assert close.status_code == 200
    assert len(close.json()["rows"]) == 1


def test_dropoff_and_invalid_filters(client: TestClient) -> None:
    """Проверяет точки отвала и ошибки на неизвестных параметрах.

    Args:
        client: тестовый клиент.

    Note:
        Фильтр по Москве должен вернуть только Москву и хотя бы одну строку
        с ``loss_rank = 1``. Неизвестная категория и неизвестный регион —
        HTTP 400 с текстом и списком ``allowed``; это контракт API, а не
        пожелание.
    """
    response: Any = client.get("/dropoff", params={"region": "Москва"})
    assert response.status_code == 200
    rows: list[dict[str, Any]] = response.json()["rows"]
    assert rows and {row["region"] for row in rows} == {"Москва"}
    worst: list[dict[str, Any]] = [row for row in rows if row["loss_rank"] == 1]
    assert worst

    bad_category: Any = client.get("/funnel", params={"category": "Космонавтика"})
    assert bad_category.status_code == 400
    assert "allowed" in bad_category.json()["detail"]

    bad_region: Any = client.get("/dropoff", params={"region": "Луна"})
    assert bad_region.status_code == 400
