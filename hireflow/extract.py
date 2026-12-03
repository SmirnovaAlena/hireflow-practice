"""Извлечение пяти источников данных: CSV, JSON-массив, JSON Lines.

Модуль отвечает только за чтение файлов и приведение каждой строки к
``dict[str, Any]``. Никакой очистки, нормализации и записи в БД здесь нет:
этим занимаются ``hireflow.transform`` и ``hireflow.warehouse``.

Почему ошибки обрабатываются построчно:

* источник может содержать одну битую строку JSON — из-за неё нельзя терять
  остальные 1538 откликов;
* все проблемы складываются в ``ExtractResult.errors`` и дублируются в лог,
  поэтому пайплайн продолжает работу, а факт потери виден в отчёте.

Отсутствие самого файла — другая ситуация: без источника считать нечего,
поэтому ``_read_*`` бросают ``FileNotFoundError`` с путём, а пайплайн
завершается с понятной ошибкой.
"""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeAlias

from .config import Settings

log: logging.Logger = logging.getLogger(__name__)

# Одна запись источника в сыром виде. CSV-поля — строки, JSON может содержать
# вложенные объекты и списки, поэтому значение — `Any`.
RawRecord: TypeAlias = dict[str, Any]

# Описание ошибки чтения: файл, позиция (строка или индекс) и текст ошибки.
ExtractError: TypeAlias = dict[str, Any]


@dataclass
class ExtractResult:
    """Все пять источников после чтения плюс список ошибок чтения.

    Attributes:
        employers: строки ``employers.csv``.
        vacancies_batch1: строки ``vacancies_batch1.csv``.
        vacancies_batch2: объекты ``vacancies_batch2.json``.
        candidates: строки ``candidates.csv`` (содержат ПДн — дальше их
            отфильтрует ``transform.build_candidates``).
        applications: строки ``applications.jsonl``.
        errors: ошибки чтения; каждая запись описывает файл и позицию.
    """

    employers: list[RawRecord] = field(default_factory=list)
    vacancies_batch1: list[RawRecord] = field(default_factory=list)
    vacancies_batch2: list[RawRecord] = field(default_factory=list)
    candidates: list[RawRecord] = field(default_factory=list)
    applications: list[RawRecord] = field(default_factory=list)
    errors: list[ExtractError] = field(default_factory=list)

    def row_counts(self) -> dict[str, int]:
        """Возвращает число прочитанных строк по каждому источнику.

        Returns:
            Словарь с ключами ``employers``, ``vacancies_batch1``,
            ``vacancies_batch2``, ``candidates``, ``applications`` и
            ``extract_errors``. Используется в профиле, сводке прогона и логе.
        """
        return {
            "employers": len(self.employers),
            "vacancies_batch1": len(self.vacancies_batch1),
            "vacancies_batch2": len(self.vacancies_batch2),
            "candidates": len(self.candidates),
            "applications": len(self.applications),
            "extract_errors": len(self.errors),
        }


def _read_csv(path: Path, errors: list[ExtractError]) -> list[RawRecord]:
    """Читает CSV-файл с заголовком в первой строке.

    Args:
        path: путь к файлу источника.
        errors: общий список ошибок; сюда добавляются проблемы отдельных
            строк, чтобы не прерывать чтение.

    Returns:
        Список словарей «колонка -> значение». Все значения приводятся к
        строке; ``None`` из пустых ячеек превращается в пустую строку, крайние
        пробелы удаляются.

    Raises:
        FileNotFoundError: файла нет — без источника продолжать нельзя.

    Side effects:
        Пишет ``warning`` в лог на каждую пропущенную строку. Ошибка чтения
        строки не поднимается выше.
    """
    if not path.exists():
        raise FileNotFoundError(path)

    rows: list[RawRecord] = []
    with path.open(newline="", encoding="utf-8") as handle:
        reader: csv.DictReader[str] = csv.DictReader(handle)
        for line_no, row in enumerate(reader, start=2):
            try:
                rows.append({key: (value or "").strip() for key, value in row.items() if key is not None})
            except Exception as exc:  # pragma: no cover - защита от нестандартного CSV
                errors.append({"file": path.name, "line": line_no, "error": str(exc)})
                log.warning("пропущена строка %s:%s (%s)", path.name, line_no, exc)
    return rows


def _read_json_array(path: Path, errors: list[ExtractError]) -> list[RawRecord]:
    """Читает JSON-файл, внутри которого массив объектов.

    Args:
        path: путь к ``vacancies_batch2.json``.
        errors: общий список ошибок для не-объектов внутри массива.

    Returns:
        Список объектов массива. Не-объекты (числа, строки, ``null``)
        пропускаются и попадают в ``errors`` с индексом элемента.

    Raises:
        FileNotFoundError: файла нет.
        json.JSONDecodeError: файл не является валидным JSON. Это ошибка
            формата всего источника, а не одной записи, поэтому она
            поднимается наверх, а не глотается.
    """
    if not path.exists():
        raise FileNotFoundError(path)

    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    rows: list[RawRecord] = []
    for index, item in enumerate(payload):
        if isinstance(item, dict):
            rows.append(item)
        else:
            errors.append({"file": path.name, "index": index, "error": "не объект"})
            log.warning("пропущен элемент %s[%s]: не объект", path.name, index)
    return rows


def _read_jsonl(path: Path, errors: list[ExtractError]) -> list[RawRecord]:
    """Читает JSON Lines: по одному объекту на строку.

    Args:
        path: путь к ``applications.jsonl``.
        errors: общий список ошибок для битых строк.

    Returns:
        Список объектов; пустые строки пропускаются, битая JSON-строка
        попадает в ``errors`` с номером строки, остальные читаются дальше.
        Не-объект в строке также пропускается.

    Raises:
        FileNotFoundError: файла нет.

    Side effects:
        Пишет ``warning`` на каждую пропущенную строку.
    """
    if not path.exists():
        raise FileNotFoundError(path)

    rows: list[RawRecord] = []
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            stripped: str = line.strip()
            if not stripped:
                continue
            try:
                item: Any = json.loads(stripped)
            except json.JSONDecodeError as exc:
                errors.append({"file": path.name, "line": line_no, "error": str(exc)})
                log.warning("пропущена строка %s:%s (%s)", path.name, line_no, exc)
                continue
            if isinstance(item, dict):
                rows.append(item)
            else:
                errors.append({"file": path.name, "line": line_no, "error": "не объект"})
    return rows


def load_all(settings: Settings) -> ExtractResult:
    """Читает все пять источников из каталога, заданного конфигурацией.

    Args:
        settings: настройки проекта; используется ``settings.data_dir``.

    Returns:
        ``ExtractResult`` со списками записей и накопленными ошибками чтения.

    Raises:
        FileNotFoundError: если хотя бы одного из пяти файлов нет в каталоге.
            Пути в сообщении позволяют сразу понять, какой источник отсутствует
            или что ``HIREFLOW_DATA_DIR`` указывает не туда.

    Side effects:
        Пишет в лог путь каталога и число извлечённых строк по каждому
        источнику (формат ``извлечено employers 60``).
    """
    data_dir: Path = settings.data_dir
    log.info("извлечение из %s", data_dir)
    result: ExtractResult = ExtractResult(
        employers=_read_csv(data_dir / "employers.csv", []),
        vacancies_batch1=_read_csv(data_dir / "vacancies_batch1.csv", []),
        vacancies_batch2=_read_json_array(data_dir / "vacancies_batch2.json", []),
        candidates=_read_csv(data_dir / "candidates.csv", []),
        applications=_read_jsonl(data_dir / "applications.jsonl", []),
    )
    for name, count in result.row_counts().items():
        log.info("извлечено %-18s %5d", name, count)
    return result
