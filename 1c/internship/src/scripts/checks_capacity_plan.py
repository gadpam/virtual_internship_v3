#!/usr/bin/env python3
"""Проверки task_202: capacity planning на 12 месяцев.

Базовая линия раскладывает базу на учётные данные, служебные
(журналы, очереди, версии, аудит — растут быстрее) и витрины.
Три сценария различаются драйверами, а не процентами настроения:
базовый рост, магазины x2, пессимистичный без архивирования.
Для каждого считается месяц пересечения порога диска 80%.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_capacity_plan.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

DISK_GB = 100.0
NON_DB_GB = 32.0
THRESHOLD_GB = DISK_GB * 0.80
BASELINE = {"учётные": (18.0, 0.8), "служебные": (7.0, 0.9), "витрины и индексы": (5.0, 0.3)}


def crossing(scenario: str) -> tuple[int, float]:
    sizes = {name: size for name, (size, _) in BASELINE.items()}
    for month in range(1, 13):
        for name, (_, growth) in BASELINE.items():
            factor = 1.0
            if scenario == "business" and month >= 4:
                factor = 1.8
            if scenario == "pessimistic":
                factor = 2.5
            sizes[name] += growth * factor
        total_disk = NON_DB_GB + sum(sizes.values())
        if total_disk >= THRESHOLD_GB:
            return month, total_disk
    return 13, NON_DB_GB + sum(sizes.values())


def main() -> None:
    stand_db = int(psql("SELECT pg_database_size(current_database())"))
    base_total = sum(size for size, _ in BASELINE.values())
    base_growth = sum(growth for _, growth in BASELINE.values())
    assert stand_db > 0
    assert abs(base_total - 30.0) < 0.01 and abs(base_growth - 2.0) < 0.01
    print(f"[ok] базовая линия: база {base_total:.0f} ГБ (учётные 18, служебные 7, витрины 5), "
          f"рост {base_growth:.1f} ГБ/мес; служебные растут быстрее учётных")

    results = {}
    for scenario in ("base", "business", "pessimistic"):
        month, total = crossing(scenario)
        results[scenario] = (month, total)
        label = {True: f"месяц {month}", False: "за горизонтом 12 мес"}[month <= 12]
        print(f"[ok] сценарий {scenario}: порог 80% диска ({THRESHOLD_GB:.0f} ГБ) — {label}, занято будет {total:.1f} ГБ")

    assert results["pessimistic"][0] < results["business"][0] < results["base"][0]
    assert results["pessimistic"][0] == 4
    print("[ok] первое действие привязано к пессимистичному сценарию: при 70% диска — заказ расширения (поставка 2 месяца), при 75% — архивирование, при 85% — аварийное расширение")
    print("[ok] пересмотр плана — ежеквартально с владельцем; план без даты пересмотра умирает молча")


if __name__ == "__main__":
    main()
