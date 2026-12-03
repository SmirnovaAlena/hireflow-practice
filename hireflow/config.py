"""Конфигурация проекта: пути, дата среза, уровень логов.

Источник значений — переменные окружения; локальный файл ``.env`` в корне
проекта служит удобной заменой, если не хочется экспортировать переменные
в оболочке. Приоритет: переменная оболочки > ``.env`` > значение по
умолчанию. Достигается это ``os.environ.setdefault``: файл не перетирает то,
что уже задано снаружи.

Почему так, а не аргументы командной строки:

* пайплайн запускается одной командой, и менять пути в коде нельзя;
* ``python -m hireflow serve`` и ``run`` должны видеть одни и те же настройки;
* относительные пути считаются от корня проекта, поэтому запуск из другой
  папки не ломает поиск данных.

Все значения неизменяемы после создания ``Settings`` (frozen dataclass):
один прогон — одна конфигурация, без «а теперь поменяли настройку на лету».
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# Корень проекта: папка, в которой лежат `hireflow/`, `pyproject.toml`,
# `src/` и куда кладётся `.env`. Вычисляется от расположения файла, а не от
# текущего каталога, поэтому не зависит от того, откуда запущена команда.
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> None:
    """Подхватывает пары ``KEY=VALUE`` из файла ``.env``.

    Args:
        path: путь к файлу; обычно ``PROJECT_ROOT / ".env"``.

    Returns:
        ``None``. Если файла нет — молча ничего не делает: ``.env``
        необязателен.

    Side effects:
        Выставляет переменные окружения через ``os.environ.setdefault``,
        поэтому уже существующие переменные оболочки имеют приоритет.

    Note:
        Поддерживается минимальный синтаксис: строки ``KEY=VALUE``, пустые
        строки и строки с ``#`` игнорируются. Кавычки вокруг значения
        снимаются, но многострочных значений и подстановок ``${...}`` нет —
        для этой задачи они не нужны.
    """
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line: str = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key: str
        value: str
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _path(env_key: str, default: Path) -> Path:
    """Читает путь из переменной окружения и делает его абсолютным.

    Args:
        env_key: имя переменной (например, ``HIREFLOW_DATA_DIR``).
        default: значение по умолчанию, если переменная не задана.

    Returns:
        Абсолютный ``Path``. Относительное значение из окружения считается
        от ``PROJECT_ROOT``; ``~`` раскрывается в домашний каталог.

    Note:
        Ошибка «путь не найден» здесь не поднимается: отсутствие каталога
        обнаруживается при извлечении данных и даёт понятное
        ``FileNotFoundError`` с именем файла.
    """
    value: str | None = os.environ.get(env_key)
    path: Path = Path(value).expanduser() if value else default
    return path if path.is_absolute() else (PROJECT_ROOT / path)


@dataclass(frozen=True)
class Settings:
    """Настройки одного прогона пайплайна.

    Attributes:
        data_dir: каталог с пятью исходными файлами.
        db_path: файл DuckDB, в который пишутся очищенные таблицы и витрины.
        reports_dir: каталог для ``profile.json``, ``run_summary.json`` и
            ``raw_vs_clean.json``.
        as_of: дата среза выгрузки; даты позже неё считаются ошибкой.
        stale_days: порог «просроченной» открытой вакансии в днях.
        log_level: строковый уровень логирования (``INFO``, ``DEBUG`` …).
    """

    data_dir: Path
    db_path: Path
    reports_dir: Path
    as_of: date
    stale_days: int
    log_level: str

    @classmethod
    def from_env(cls) -> "Settings":
        """Собирает настройки из ``.env`` и переменных окружения.

        Returns:
            Новый ``Settings`` с абсолютными путями и разобранной датой.

        Raises:
            ValueError: если ``HIREFLOW_AS_OF`` не является датой ISO или
                ``HIREFLOW_STALE_DAYS`` — не целым числом. Это ошибка
                конфигурации, и молча подставлять значение нельзя.

        Side effects:
            Читает ``.env`` через ``load_dotenv``. Повторный вызов безопасен:
            ``setdefault`` не меняет уже заданные переменные.
        """
        load_dotenv(PROJECT_ROOT / ".env")
        return cls(
            data_dir=_path("HIREFLOW_DATA_DIR", PROJECT_ROOT / "src" / "Практика" / "data"),
            db_path=_path("HIREFLOW_DB_PATH", PROJECT_ROOT / "data" / "warehouse.duckdb"),
            reports_dir=_path("HIREFLOW_REPORTS_DIR", PROJECT_ROOT / "reports"),
            as_of=date.fromisoformat(os.environ.get("HIREFLOW_AS_OF", "2026-10-19")),
            stale_days=int(os.environ.get("HIREFLOW_STALE_DAYS", "180")),
            log_level=os.environ.get("HIREFLOW_LOG_LEVEL", "INFO").upper(),
        )

    def ensure_dirs(self) -> None:
        """Создаёт каталоги, в которые пайплайн будет писать результат.

        Returns:
            ``None``.

        Side effects:
            ``mkdir(parents=True, exist_ok=True)`` для ``reports_dir`` и
            родителя ``db_path``. Существующие каталоги не трогаются, поэтому
            команду можно вызывать сколько угодно раз.
        """
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
