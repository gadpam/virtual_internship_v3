#!/usr/bin/env python3
"""Проверки task_190: оптимизация «отчёта директора».

Плохая версия четыре раза агрегирует миллион движений за весь
год и возвращает 10 000 широких строк в приложение, где уже
выбирается топ-20. Оптимизированная: отбор периода и складов
протолкнут в один проход, агрегат материализован, измерения
подключаются только к топ-20, поля узкие, в конце добавлен
индекс под предикаты. Результат обязан совпасть построчно.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_director_report.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PLANS = ROOT / "tools" / "sql" / "plans"
PERIOD = "period BETWEEN DATE '2026-01-08' AND DATE '2026-01-14'"
WAREHOUSES = "warehouse IN (1, 2, 3, 4, 5)"

BAD_SQL = f"""
WITH sales_all AS (
    SELECT product_id, sum(qty) AS qty, sum(amount) AS amount
    FROM perf190.movements GROUP BY product_id
), returns_all AS (
    SELECT product_id, sum(amount) AS return_amount
    FROM perf190.movements WHERE kind = 'return' GROUP BY product_id
), target AS (
    SELECT product_id, sum(qty) AS target_qty, sum(amount) AS target_amount,
           sum(CASE WHEN kind = 'return' THEN amount ELSE 0 END) AS target_returns
    FROM perf190.movements
    WHERE {PERIOD} AND {WAREHOUSES}
    GROUP BY product_id
), activity_all AS (
    SELECT product_id, count(*) AS operations
    FROM perf190.movements GROUP BY product_id
)
SELECT p.id, p.name, p.long_description,
       COALESCE(s.qty, 0), COALESCE(s.amount, 0), COALESCE(r.return_amount, 0),
       COALESCE(t.target_qty, 0), COALESCE(t.target_amount, 0),
       COALESCE(t.target_returns, 0), COALESCE(a.operations, 0)
FROM perf190.products p
LEFT JOIN sales_all s ON s.product_id = p.id
LEFT JOIN returns_all r ON r.product_id = p.id
LEFT JOIN target t ON t.product_id = p.id
LEFT JOIN activity_all a ON a.product_id = p.id
"""

OPTIMIZED_SQL = f"""
WITH agg AS MATERIALIZED (
    SELECT product_id,
           sum(qty) AS qty,
           sum(amount) AS amount,
           sum(CASE WHEN kind = 'return' THEN amount ELSE 0 END) AS return_amount
    FROM perf190.movements
    WHERE {PERIOD} AND {WAREHOUSES}
    GROUP BY product_id
), top20 AS (
    SELECT * FROM agg ORDER BY amount DESC, product_id LIMIT 20
)
SELECT t.product_id, p.name, t.qty, t.amount, t.return_amount
FROM top20 t
JOIN perf190.products p ON p.id = t.product_id
ORDER BY t.amount DESC, t.product_id
"""


def execution_ms(sql: str) -> float:
    payload = json.loads(psql(
        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql))[0]
    return float(payload["Execution Time"])


def rows(sql: str) -> list[list[str]]:
    return [line.split("|") for line in psql(sql).splitlines() if "|" in line]


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS perf190 CASCADE;
CREATE SCHEMA perf190;
CREATE TABLE perf190.products (
    id int PRIMARY KEY, name text NOT NULL, long_description text NOT NULL);
CREATE TABLE perf190.movements (
    id bigint PRIMARY KEY, period date NOT NULL, warehouse int NOT NULL,
    product_id int NOT NULL, kind text NOT NULL,
    qty numeric NOT NULL, amount numeric NOT NULL);
INSERT INTO perf190.products
SELECT g, 'Товар ' || g, repeat('Описание товара с характеристиками ', 8)
FROM generate_series(1, 10000) g;
INSERT INTO perf190.movements
SELECT g,
       DATE '2026-01-01' + (g % 365),
       1 + (g % 20),
       1 + (g % 10000),
       CASE WHEN g % 19 = 0 THEN 'return' ELSE 'sale' END,
       1 + (g % 17),
       (1 + (g % 997)) / 10.0
FROM generate_series(1, 1000000) g;
ANALYZE perf190.products;
ANALYZE perf190.movements;
""")

    bad_ms = execution_ms(BAD_SQL)
    bad_rows = rows(BAD_SQL)
    expected = []
    for row in bad_rows:
        target_qty, target_amount, target_returns = row[6], row[7], row[8]
        if float(target_amount) > 0:
            expected.append((int(row[0]), row[1], float(target_qty),
                             float(target_amount), float(target_returns)))
    expected.sort(key=lambda item: (-item[3], item[0]))
    expected = expected[:20]

    optimized_no_index_ms = execution_ms(OPTIMIZED_SQL)
    psql("""
CREATE INDEX perf190_movements_period_wh_product_idx
ON perf190.movements (period, warehouse, product_id) INCLUDE (qty, amount, kind);
VACUUM ANALYZE perf190.movements;
""")
    optimized_ms = execution_ms(OPTIMIZED_SQL)
    optimized_rows = rows(OPTIMIZED_SQL)
    actual = [(int(r[0]), r[1], float(r[2]), float(r[3]), float(r[4]))
              for r in optimized_rows]

    PLANS.mkdir(parents=True, exist_ok=True)
    (PLANS / "task_190_before.sqlplan").write_text(
        psql("EXPLAIN (ANALYZE, BUFFERS) " + BAD_SQL) + "\n", encoding="utf-8")
    (PLANS / "task_190_after.sqlplan").write_text(
        psql("EXPLAIN (ANALYZE, BUFFERS) " + OPTIMIZED_SQL) + "\n", encoding="utf-8")

    assert len(bad_rows) == 10_000, len(bad_rows)
    assert len(actual) == 20 and actual == expected, (actual[:3], expected[:3])
    assert optimized_ms * 5 < bad_ms, (optimized_ms, bad_ms)
    print(f"[ok] эталон совпал построчно: топ-20 оптимизированного отчёта = топ-20 из плохой версии по тем же данным")
    print(f"[ok] время: плохо {bad_ms:.1f} мс -> структура без индекса {optimized_no_index_ms:.1f} мс -> с индексом {optimized_ms:.1f} мс "
          f"(ускорение {bad_ms / optimized_ms:.1f} раза)")
    print(f"[ok] объём в приложение: {len(bad_rows)} широких строк -> {len(actual)} узких; агрегация и LIMIT выполняются в СУБД")


if __name__ == "__main__":
    main()
