"""Общие фикстуры тестов: один прогон пайплайна на реальных файлах.

Тесты работают с настоящими источниками из ``src/Практика/data``, но пишут
БД и отчёты во временный каталог pytest. Поэтому проверки не зависят от
рабочего ``data/warehouse.duckdb`` и не портят его.

Область видимости ``session``: полный прогон стоит несколько секунд, и
повторять его для каждого теста бессмысленно. Тесты, которым нужен чистый
прогон, вызывают ``pipeline.run`` сами (например, проверка идемпотентности).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hireflow import pipeline
from hireflow.config import Settings


@pytest.fixture(scope="session")
def monkeypatch_session() -> Iterator[pytest.MonkeyPatch]:
    """Даёт ``MonkeyPatch``, живущий всю тестовую сессию.

    Returns:
        Итератор из одного ``MonkeyPatch``; после тестов изменения
        окружения откатываются.

    Note:
        Штатный ``monkeypatch`` имеет область ``function`` и не подходит для
        session-фикстур; этот вариант нужен, чтобы подменить пути один раз
        на весь прогон.
    """
    patcher: pytest.MonkeyPatch = pytest.MonkeyPatch()
    yield patcher
    patcher.undo()


@pytest.fixture(scope="session")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Создаёт временный каталог сессии для БД и отчётов.

    Args:
        tmp_path_factory: фабрика временных каталогов pytest.

    Returns:
        Путь к уникальному каталогу вида ``.../hireflow0``.
    """
    return tmp_path_factory.mktemp("hireflow")


@pytest.fixture(scope="session")
def settings(workspace: Path, monkeypatch_session: pytest.MonkeyPatch) -> Settings:
    """Настройки, направленные во временный каталог.

    Args:
        workspace: временный каталог сессии.
        monkeypatch_session: патчер окружения на всю сессию.

    Returns:
        ``Settings``, где ``HIREFLOW_DB_PATH`` и ``HIREFLOW_REPORTS_DIR``
        указывают в ``workspace``, а логи приглушены до ``WARNING``.

    Note:
        ``HIREFLOW_DATA_DIR`` не подменяется: тесты читают реальные данные
        задания, чтобы проверять настоящие числа.
    """
    monkeypatch_session.setenv("HIREFLOW_DB_PATH", str(workspace / "warehouse.duckdb"))
    monkeypatch_session.setenv("HIREFLOW_REPORTS_DIR", str(workspace / "reports"))
    monkeypatch_session.setenv("HIREFLOW_LOG_LEVEL", "WARNING")
    return Settings.from_env()


@pytest.fixture(scope="session")
def summary(settings: Settings) -> dict[str, Any]:
    """Выполняет пайплайн один раз и возвращает сводку прогона.

    Args:
        settings: настройки с временными путями.

    Returns:
        ``run_summary``: числа таблиц, витрин и статистика очистки.

    Note:
        Этот fixture — предусловие почти всех проверок: если он упал,
        пайплайн сломан, и отдельные тесты не имеют смысла.
    """
    return pipeline.run(settings)
