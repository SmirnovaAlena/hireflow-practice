"""Настройка журналирования пайплайна.

Зачем отдельный модуль:

* все команды (``run``, ``profile``, ``raw-compare``, ``serve``) должны
  писать логи в одном формате;
* ``configure`` можно вызывать многократно (например, из тестов и CLI), и он
  не должен добавлять второй обработчик и дублировать строки;
* сообщения идут в ``stderr``, чтобы ``stdout`` оставался машиночитаемым
  JSON, который печатают команды.

Формат строки: ``время уровень имя_модуля: сообщение``, время — ``ЧЧ:ММ:СС``.
Уровень задаётся настройкой ``HIREFLOW_LOG_LEVEL`` (по умолчанию ``INFO``).
"""

from __future__ import annotations

import logging
import sys

# Имя обработчика — маркер идемпотентности: если обработчик с таким именем уже
# есть в корневом логгере, второй не добавляется.
HANDLER_NAME: str = "hireflow"

# Формат сообщения и формат времени. Вынесены в константы, чтобы тесты и
# документация могли ссылаться на одно и то же значение.
LOG_FORMAT: str = "%(asctime)s %(levelname)s %(name)s: %(message)s"
DATE_FORMAT: str = "%H:%M:%S"


def configure(level: str = "INFO") -> None:
    """Настраивает корневой логгер для вывода в ``stderr``.

    Args:
        level: строковый уровень (``DEBUG``, ``INFO``, ``WARNING`` …).
            Значение приходит из ``Settings.log_level``.

    Returns:
        ``None``.

    Side effects:
        Устанавливает уровень корневого логгера и при первом вызове добавляет
        ``StreamHandler`` с именем ``hireflow`` и общим форматом. Повторные
        вызовы меняют только уровень и не дублируют вывод.

    Note:
        Библиотечные логгеры (``uvicorn``, ``duckdb``) наследуют уровень
        корневого, поэтому ``DEBUG`` включает и их подробный вывод.
    """
    root: logging.Logger = logging.getLogger()
    root.setLevel(level)

    for handler in root.handlers:
        if handler.name == HANDLER_NAME:
            return

    handler: logging.StreamHandler = logging.StreamHandler(sys.stderr)
    handler.name = HANDLER_NAME
    handler.setFormatter(logging.Formatter(LOG_FORMAT, DATE_FORMAT))
    root.addHandler(handler)
