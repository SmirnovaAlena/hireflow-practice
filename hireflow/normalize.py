"""Нормализация справочных значений и разбор «грязных» полей источников.

Модуль вынесен из ``transform``: те же правила нужны и очистке
(``hireflow.transform``), и профилированию (``hireflow.quality``), поэтому они
живут в одном месте и не расходятся.

Что здесь нормализуется и почему:

* **регион** — в batch1 поле вводится вручную: 22 варианта написания
  («Москва», «москва», «г. Москва», «MSK», «Moscow», «СПб», «Питер»…)
  сводятся к 8 каноническим городам. Неизвестное значение становится
  строкой ``UNKNOWN_REGION``, а не теряется молча.
* **категория** — регистр и пробелы приводятся к одному из 7 значений
  справочника ``CATEGORIES``; всё остальное — ``«Прочее»``.
* **зарплата** — эволюция схемы: в batch1 это строка ``"80000-120000"``,
  в batch2 — объект ``{"min": ..., "max": ...}``. Отрицательная,
  инвертированная или отсутствующая зарплата превращается в ``(None, None)``.
* **дата** — ISO-строка ``YYYY-MM-DD`` в ``datetime.date``; пустое или
  неразбираемое значение — ``None``.

Все функции модуля чистые: не пишут в БД, не логируют и не меняют входные
данные. Счётчики отброшенного ведёт вызывающий код, чтобы один и тот же факт
не считался дважды.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, cast

# Стадии воронки в порядке прохождения: индекс используется как «насколько
# далеко дошёл отклик».
FUNNEL_STAGES: tuple[str, ...] = ("response", "viewed", "interview", "offer", "hired")
STAGE_INDEX: dict[str, int] = {stage: index for index, stage in enumerate(FUNNEL_STAGES)}

# `rejected` — терминальная стадия: она не двигает воронку вперёд, но является
# допустимым значением поля `stage` и элементом истории.
KNOWN_STAGES: frozenset[str] = frozenset(FUNNEL_STAGES) | {"rejected"}

# Справочники категориальных полей. Значения за пределами справочника не
# отбрасываются, а помечаются (`«Прочее»`, `unknown`), чтобы потерю было видно.
CATEGORIES: tuple[str, ...] = (
    "Разработка",
    "Продажи",
    "Маркетинг",
    "Логистика",
    "Поддержка",
    "HR",
    "Производство",
)
STATUSES: tuple[str, ...] = ("open", "closed", "archived")
WORK_FORMATS: tuple[str, ...] = ("office", "remote", "hybrid")
SOURCES: tuple[str, ...] = ("site", "mobile", "referral")

# Заглушка для региона, который не удалось распознать. Такой регион остаётся в
# данных отдельной строкой, а не превращается в пустую строку.
UNKNOWN_REGION: str = "Неизвестно"

# Формат зарплаты в batch1: два целых числа через дефис, допускается минус.
SALARY_TEXT_RE: re.Pattern[str] = re.compile(r"^\s*(-?\d+)\s*-\s*(-?\d+)\s*$")

# Варианты написания -> канонический город. Ключи в нижнем регистре, без
# лишних пробелов: сравнение идёт после `" ".join(text.split()).lower()`.
REGION_ALIASES: dict[str, str] = {
    "москва": "Москва",
    "г. москва": "Москва",
    "msk": "Москва",
    "moscow": "Москва",
    "санкт-петербург": "Санкт-Петербург",
    "г. санкт-петербург": "Санкт-Петербург",
    "санкт-петербург ": "Санкт-Петербург",
    "спб": "Санкт-Петербург",
    "питер": "Санкт-Петербург",
    "spb": "Санкт-Петербург",
    "новосибирск": "Новосибирск",
    "г. новосибирск": "Новосибирск",
    "нск": "Новосибирск",
    "екатеринбург": "Екатеринбург",
    "г. екатеринбург": "Екатеринбург",
    "екб": "Екатеринбург",
    "краснодар": "Краснодар",
    "казань": "Казань",
    "самара": "Самара",
    "нижний новгород": "Нижний Новгород",
}
CANONICAL_REGIONS: frozenset[str] = frozenset(REGION_ALIASES.values())


def parse_date(value: object) -> date | None:
    """Разбирает дату из ISO-строки источника.

    Args:
        value: значение поля источника (обычно ``str`` вида ``2026-10-19``,
            но может быть ``None`` или пустой строкой).

    Returns:
        ``datetime.date`` для корректной непустой даты, иначе ``None``.
        ``None`` означает «даты нет»: отсутствие, пустую строку или
        неразбираемый формат. Вызывающий код сам решает, отбросить запись
        или записать ``NULL``.

    Note:
        Раньше в ``transform`` битая непустая дата давала исключение, а в
        ``quality`` — ``None``. Здесь поведение одно: «нет даты»; обе ветки
        в любом случае отбрасывали запись, поэтому решение не изменилось.
    """
    text: str = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def normalize_region(raw: object) -> str:
    """Приводит произвольное написание региона к каноническому городу.

    Args:
        raw: значение из источника; ``None``, пустая строка, лишние пробелы
            и разный регистр допустимы.

    Returns:
        Название из ``CANONICAL_REGIONS`` или ``UNKNOWN_REGION``, если вариант
        не описан в ``REGION_ALIASES``. Функция никогда не возвращает пустую
        строку и не теряет запись.

    Example:
        ``" г. Москва "`` -> ``"Москва"``, ``"MSK"`` -> ``"Москва"``,
        ``"Анапа"`` -> ``"Неизвестно"``.
    """
    text: str = " ".join(str(raw or "").split()).strip()
    if not text:
        return UNKNOWN_REGION
    canonical: str | None = REGION_ALIASES.get(text.lower())
    if canonical:
        return canonical
    return text if text in CANONICAL_REGIONS else UNKNOWN_REGION


def normalize_category(raw: object) -> str:
    """Приводит категорию вакансии к справочнику ``CATEGORIES``.

    Args:
        raw: значение поля ``category`` из источника.

    Returns:
        Каноническое название категории (регистр и пробелы не важны) либо
        ``"Прочее"`` для значения вне справочника. Пустая строка тоже
        становится ``"Прочее"``.
    """
    text: str = str(raw or "").strip()
    for category in CATEGORIES:
        if text.lower() == category.lower():
            return category
    return "Прочее"


def _valid_salary_bounds(low: object, high: object) -> tuple[int | None, int | None]:
    """Проверяет пару границ зарплаты и возвращает её либо ``(None, None)``.

    Args:
        low: нижняя граница (``None``, если в источнике её нет).
        high: верхняя граница (``None``, если в источнике её нет).

    Returns:
        ``(low, high)`` как ``int``, если обе границы заданы, неотрицательны и
        ``low <= high``. Во всех остальных случаях — ``(None, None)``: одна
        NULL-граница хуже, чем честное «зарплата неизвестна».

    Note:
        Приведение к ``int`` бросает ``ValueError``/``TypeError`` на мусоре
        (например, строке ``"abc"``) — это ошибка источника, и вызывающий код
        ловит её как невалидную запись.
    """
    if low is None or high is None:
        return None, None
    low_int: int = int(cast(Any, low))
    high_int: int = int(cast(Any, high))
    if low_int < 0 or high_int < 0 or low_int > high_int:
        return None, None
    return low_int, high_int


def parse_salary_v1(text: object) -> tuple[int | None, int | None]:
    """Разбирает зарплату batch1 из строки вида ``"80000-120000"``.

    Args:
        text: строка ``salary_range``; пустая строка и ``None`` допустимы.

    Returns:
        ``(min, max)`` для корректной строки, иначе ``(None, None)``.
        Отрицательная или инвертированная пара тоже даёт ``(None, None)``.

    Example:
        ``"100000-150000"`` -> ``(100000, 150000)``;
        ``"-210000-315000"`` -> ``(None, None)``.
    """
    match: re.Match[str] | None = SALARY_TEXT_RE.match(str(text or ""))
    if not match:
        return None, None
    return _valid_salary_bounds(int(match.group(1)), int(match.group(2)))


def parse_salary_v2(salary: object) -> tuple[int | None, int | None]:
    """Разбирает зарплату batch2 из объекта ``{"min": ..., "max": ...}``.

    Args:
        salary: значение поля ``salary`` из JSON; ожидается ``dict``, но
            допустимы ``None`` и любой другой тип — они дают «зарплаты нет».

    Returns:
        ``(min, max)`` для корректного объекта, иначе ``(None, None)``.
        Поле ``currency`` здесь не проверяется: его значение сохраняет
        вызывающий код, а к границам оно отношения не имеет.
    """
    if not isinstance(salary, dict):
        return None, None
    payload: dict[str, Any] = cast(dict[str, Any], salary)
    return _valid_salary_bounds(payload.get("min"), payload.get("max"))


def optional_int(value: object) -> int | None:
    """Превращает числовое поле источника в ``int`` или ``None``.

    Args:
        value: значение из источника, обычно строка (CSV) или число (JSON).

    Returns:
        ``int``, если после обрезки пробелов значение состоит только из цифр;
        иначе ``None`` (пусто, отрицательное число, дробь, текст).

    Note:
        Для идентификаторов это безопасно: ``0`` и отрицательные значения как
        id не используются, а внешний ключ всё равно проверяется отдельно.
    """
    text: str = str(value or "").strip()
    return int(text) if text.isdigit() else None
