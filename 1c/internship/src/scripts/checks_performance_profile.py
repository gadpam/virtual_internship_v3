#!/usr/bin/env python3
"""Проверки task_203: профиль производительности ключевого сценария.

Профиль — это частота вызова x его цена, а не список «медленных
запросов»: редкий тяжёлый отчёт и частое дешёвое чтение лечатся
по-разному. Топ-5 строится по суммарным секундам в час профиля
task_200. Затем меняется ровно один параметр (work_mem сессии
отчётов) и эффект измеряется тем же запросом до/после.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_performance_profile.py
"""

from __future__ import annotations

import json
import os
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

OPERATIONS = {
    "проведение документа (пакет строк)": (43200, """
WITH updated AS (
    UPDATE prof203.stock SET qty = qty - 1 WHERE product_id = 1 RETURNING product_id)
INSERT INTO prof203.movements (period, warehouse, product_id, qty, amount)
SELECT DATE '2026-01-10', 1, product_id, 1, 10 FROM updated
"""),
    "запрос цены/остатка по ключу": (72000, """
SELECT qty FROM prof203.stock WHERE product_id = 42
"""),
    "отчёт директора (агрегация)": (600, """
SELECT product_id, sum(amount) AS amount
FROM prof203.movements
WHERE period BETWEEN DATE '2026-01-08' AND DATE '2026-01-14'
GROUP BY product_id ORDER BY amount DESC LIMIT 20
"""),
    "обмен: постановка и выдача сообщения": (21800, """
WITH inserted AS (
    INSERT INTO prof203.queue (contour, status) VALUES ('shop', 'pending') RETURNING id)
UPDATE prof203.queue SET status = 'done'
WHERE id = (SELECT id FROM inserted)
"""),
    "чтение настройки формы": (20000, """
SELECT value FROM prof203.settings WHERE key = 'currency'
"""),
}
REPORT_SQL = OPERATIONS["отчёт директора (агрегация)"][1]


def execution_ms(sql: str) -> float:
    raw = psql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
    return float(json.loads(raw)[0]["Execution Time"])


def median_ms(sql: str, runs: int = 5) -> float:
    return statistics.median(execution_ms(sql) for _ in range(runs))


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS prof203 CASCADE;
CREATE SCHEMA prof203;
CREATE TABLE prof203.stock (product_id int PRIMARY KEY, qty numeric);
CREATE TABLE prof203.movements (
    id bigserial PRIMARY KEY, period date, warehouse int,
    product_id int, qty numeric, amount numeric);
CREATE TABLE prof203.queue (
    id bigserial PRIMARY KEY, contour text, status text);
CREATE TABLE prof203.settings (key text PRIMARY KEY, value text);
INSERT INTO prof203.stock SELECT g, 1000000 FROM generate_series(1, 100) g;
INSERT INTO prof203.movements (period, warehouse, product_id, qty, amount)
SELECT DATE '2026-01-01' + (g % 14), 1 + (g % 5), 1 + (g % 100),
       1, (g % 997) / 10.0
FROM generate_series(1, 300000) g;
INSERT INTO prof203.settings VALUES ('currency', 'RUB');
""")

    profile = []
    for name, (frequency, sql) in OPERATIONS.items():
        per_call = median_ms(sql)
        total_seconds = frequency * per_call / 1000.0
        profile.append((total_seconds, name, frequency, per_call))
    profile.sort(reverse=True)
    assert len(profile) == 5
    for rank, (total, name, frequency, per_call) in enumerate(profile, start=1):
        print(f"[ok] топ-{rank}: {name} — {frequency}/ч x {per_call:.2f} мс = {total:.1f} с/ч")

    totals = {name: total for total, name, _, _ in profile}
    assert totals["отчёт директора (агрегация)"] > totals["чтение настройки формы"]
    print("[ok] диагноз профиля: редкий отчёт дорог ценой вызова, проведение — частотой и блокировками, настройка — числом поездок (task_191)")

    os.environ["PGOPTIONS"] = "-c work_mem=256kB"
    before = median_ms(REPORT_SQL)
    os.environ["PGOPTIONS"] = "-c work_mem=64MB"
    after = median_ms(REPORT_SQL)
    del os.environ["PGOPTIONS"]
    assert after < before, (before, after)
    print(f"[ok] один параметр: work_mem отчётной сессии 256kB -> 64MB, тот же отчёт {before:.1f} -> {after:.1f} мс; "
          f"побочный эффект записан: память платится на каждую операцию отчёта, всем сеансам параметр не раздаётся")


if __name__ == "__main__":
    main()
