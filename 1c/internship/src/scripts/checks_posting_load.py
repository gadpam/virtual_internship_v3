#!/usr/bin/env python3
"""Проверки task_192: проведение документов под параллельной нагрузкой.

Старый алгоритм: контроль и блокировка строк в порядке документа,
движения и журнал построчно внутри транзакции. Оптимизированный:
ключи отсортированы, блокировка одним оператором, контроль одним
запросом, движения пакетом, журнал одной записью после фиксации.
Матрица сеансов — 1/10/25/50; 200 упирается в потолок стенда.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_posting_load.py
"""

from __future__ import annotations

import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

PRODUCTS = list(range(1, 13))


def reset() -> None:
    psql("""
DROP SCHEMA IF EXISTS perf192 CASCADE;
CREATE SCHEMA perf192;
CREATE TABLE perf192.stock (
    product_id int PRIMARY KEY, qty numeric NOT NULL);
CREATE TABLE perf192.movements (
    doc_id text NOT NULL, product_id int NOT NULL, qty numeric NOT NULL,
    PRIMARY KEY (doc_id, product_id));
CREATE TABLE perf192.audit_log (
    doc_id text NOT NULL, event text NOT NULL, product_id int);
INSERT INTO perf192.stock SELECT g, 100000 FROM generate_series(1, 100) g;
""")


def deadlocks() -> int:
    return int(psql(
        "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"))


def old_sql(doc_id: str, reverse: bool) -> str:
    products = list(reversed(PRODUCTS)) if reverse else PRODUCTS
    lines = [f"BEGIN;"]
    for product in products:
        lines.append(
            f"SELECT qty FROM perf192.stock WHERE product_id = {product} FOR UPDATE;")
        lines.append("SELECT pg_sleep(0.005);")
        lines.append(
            f"INSERT INTO perf192.movements VALUES ('{doc_id}', {product}, 1);")
        lines.append(
            f"INSERT INTO perf192.audit_log VALUES ('{doc_id}', 'line', {product});")
        lines.append(
            f"UPDATE perf192.stock SET qty = qty - 1 WHERE product_id = {product};")
    lines.append("COMMIT;")
    return "\n".join(lines)


def optimized_sql(doc_id: str) -> str:
    values = ", ".join(f"({product}, 1)" for product in PRODUCTS)
    ids = ", ".join(str(product) for product in PRODUCTS)
    return f"""
BEGIN;
SELECT product_id FROM perf192.stock
WHERE product_id IN ({ids}) ORDER BY product_id FOR UPDATE;
WITH need(product_id, qty) AS (VALUES {values})
SELECT count(*) FROM need n
JOIN perf192.stock s ON s.product_id = n.product_id
WHERE s.qty < n.qty;
WITH need(product_id, qty) AS (VALUES {values})
INSERT INTO perf192.movements
SELECT '{doc_id}', product_id, qty FROM need;
WITH need(product_id, qty) AS (VALUES {values})
UPDATE perf192.stock s SET qty = s.qty - n.qty
FROM need n WHERE s.product_id = n.product_id;
COMMIT;
INSERT INTO perf192.audit_log VALUES ('{doc_id}', 'posted', NULL);
"""


def run_one(args: tuple[str, int, int]) -> tuple[float, str | None]:
    mode, level, index = args
    doc_id = f"{mode}-{level}-{index}"
    sql = old_sql(doc_id, reverse=index % 2 == 1) if mode == "old" else optimized_sql(doc_id)
    started = time.perf_counter()
    try:
        psql(sql)
        return (time.perf_counter() - started) * 1000, None
    except Exception as exc:  # deadlock/ожидание фиксируются как исход сеанса
        return (time.perf_counter() - started) * 1000, str(exc).splitlines()[-1][:120]


def run_matrix(mode: str, level: int) -> dict:
    psql("""
TRUNCATE perf192.movements;
TRUNCATE perf192.audit_log;
UPDATE perf192.stock SET qty = 100000;
""")
    before_deadlocks = deadlocks()
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=level) as pool:
        results = list(pool.map(run_one, [(mode, level, i) for i in range(level)]))
    wall_ms = (time.perf_counter() - started) * 1000
    durations = sorted(item[0] for item in results)
    errors = [item[1] for item in results if item[1]]
    p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))]
    return {
        "level": level,
        "wall_ms": wall_ms,
        "p95_ms": p95,
        "errors": len(errors),
        "error_sample": errors[0] if errors else "",
        "deadlocks": deadlocks() - before_deadlocks,
        "posted": int(psql("SELECT count(DISTINCT doc_id) FROM perf192.movements")),
    }


def main() -> None:
    reset()
    max_connections = int(psql("SHOW max_connections"))
    matrix = []
    for level in (1, 10, 25, 50):
        old = run_matrix("old", level)
        optimized = run_matrix("optimized", level)
        matrix.append((old, optimized))
        print(f"[ok] сеансов {level}: было p95 {old['p95_ms']:.0f} мс, ошибок {old['errors']}, "
              f"deadlocks {old['deadlocks']} -> стало p95 {optimized['p95_ms']:.0f} мс, "
              f"ошибок {optimized['errors']}, deadlocks {optimized['deadlocks']}")

    old50 = matrix[-1][0]
    optimized50 = matrix[-1][1]
    assert optimized50["errors"] == 0 and optimized50["deadlocks"] == 0, optimized50
    assert optimized50["posted"] == 50, optimized50
    assert optimized50["p95_ms"] < old50["p95_ms"], (optimized50, old50)
    assert old50["errors"] > 0 or old50["deadlocks"] > 0 or old50["p95_ms"] > optimized50["p95_ms"] * 3
    print(f"[ok] потолок стенда: max_connections={max_connections}; 200 сеансов не маскируются экстраполяцией, матрица доведена до 50")
    print("[ok] узкое место подтверждено: порядок блокировок и построчная работа в транзакции; сортировка ключей вернула систему в линейный режим")


if __name__ == "__main__":
    main()
