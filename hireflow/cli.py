"""CLI: один вход для всех операций проекта.

    python -m hireflow run          # пайплайн целиком, идемпотентно
    python -m hireflow profile      # только профилирование сырых данных
    python -m hireflow raw-compare  # SQL по сырым данным и сравнение с витринами
    python -m hireflow serve        # HTTP API поверх витрин

Модуль только разбирает аргументы, настраивает логирование и вызывает
соответствующую функцию. Логика живёт в ``pipeline``, ``raw_queries`` и
``api``; здесь её нет, чтобы команды и API не расходились в поведении.

Все команды печатают в ``stdout`` JSON (машиночитаемо), а логи идут в
``stderr`` (см. ``hireflow.logging_setup``).
"""

from __future__ import annotations

import argparse
import json
import logging
from typing import Any

from . import pipeline, raw_queries
from .config import Settings
from .logging_setup import configure

log: logging.Logger = logging.getLogger(__name__)


def _print(payload: dict[str, Any]) -> None:
    """Печатает словарь в stdout как JSON.

    Args:
        payload: результат команды; даты и другие не-``JSON`` значения
            приводятся к строке.

    Returns:
        ``None``.

    Note:
        Отступ 2 и ``ensure_ascii=False`` — чтобы вывод можно было читать
        глазами и чтобы кириллица не превращалась в ``\\uXXXX``.
    """
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> None:
    """Точка входа ``python -m hireflow``.

    Args:
        argv: аргументы без имени программы; ``None`` означает взять
            ``sys.argv[1:]``. Параметр нужен тестам и вложенным вызовам.

    Returns:
        ``None``. Код завершения задаётся исключением или ``SystemExit``
        самого ``argparse`` (неверная команда/параметр).

    Side effects:
        Настраивает логирование по ``HIREFLOW_LOG_LEVEL``; выполняет одну из
        команд: полный прогон, профиль, сравнение сырого слоя или запуск
        uvicorn. Для ``raw-compare`` дополнительно пишет
        ``reports/raw_vs_clean.json``.

    Commands:
        ``run`` — ``pipeline.run``.
        ``profile`` — ``pipeline.profile_only``.
        ``raw-compare`` — ``raw_queries.compare`` + сохранение JSON.
        ``serve`` — ``uvicorn.run("hireflow.api:app", host, port)``;
        по умолчанию ``127.0.0.1:8000``.
    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog="python -m hireflow")
    sub: argparse._SubParsersAction = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="построить витрины из сырых файлов")
    sub.add_parser("profile", help="отчёт о качестве сырых данных")
    sub.add_parser("raw-compare", help="SQL по сырым данным и сравнение с витринами")

    serve: argparse.ArgumentParser = sub.add_parser("serve", help="запустить HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    args: argparse.Namespace = parser.parse_args(argv)
    settings: Settings = Settings.from_env()
    configure(settings.log_level)

    if args.command == "run":
        _print(pipeline.run(settings))
    elif args.command == "profile":
        _print(pipeline.profile_only(settings))
    elif args.command == "raw-compare":
        result: dict[str, Any] = raw_queries.compare(settings)
        settings.reports_dir.mkdir(parents=True, exist_ok=True)
        (settings.reports_dir / "raw_vs_clean.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        _print(result)
    elif args.command == "serve":
        import uvicorn

        uvicorn.run("hireflow.api:app", host=args.host, port=args.port)
