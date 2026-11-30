#!/usr/bin/env python3
"""Проверки task_188: цена и выигрыш покрывающего индекса.

Две одинаковые таблицы движений: plain без индекса и indexed
с индексом (warehouse, product_id) INCLUDE (qty, amount).
Сначала на одинаковых 900 000 строк сравнивается чтение, затем
тремя пакетами по 100 000 строк — цена записи в обе таблицы.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_index_cost.py
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PLANS = ROOT / "tools" / "sql" / "plans"
QUERY = """
SELECT product_id, sum(qty) AS qty, sum(amount) AS amount
FROM perf188.{table}
WHERE warehouse = 7
GROUP BY product_id
ORDER BY amount DESC
LIMIT 20
"""


def explain_query(table: str) -> tuple[float, int, str]:
    sql = QUERY.format(table=table)
    raw = psql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
    payload = json.loads(raw)[0]
    plan = payload["Plan"]
    buffers = int(plan.get("Shared Hit Blocks", 0)) + int(plan.get("Shared Read Blocks", 0))
    return float(payload["Execution Time"]), buffers, psql(
        "EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + sql)


def explain_insert(table: str, start: int) -> float:
    sql = f"""
EXPLAIN (ANALYZE, BUFFERS)
INSERT INTO perf188.{table}
SELECT g, 1 + (g % 20), 1 + (g % 10000),
       DATE '2026-01-01' + (g % 365), 1 + (g % 17), (1 + (g % 997)) / 10.0
FROM generate_series({start}, {start + 99999}) g
"""
    out = psql(sql)
    match = re.search(r"Execution Time: ([0-9.]+) ms", out)
    if not match:
        raise RuntimeError(out)
    return float(match.group(1))


def median_query(table: str) -> tuple[float, int, str]:
    runs = [explain_query(table) for _ in range(3)]
    times = [run[0] for run in runs]
    buffers = runs[-1][1]
    return statistics.median(times), buffers, runs[-1][2]


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS perf188 CASCADE;
CREATE SCHEMA perf188;
CREATE TABLE perf188.base_movements (
    id bigint, warehouse int, product_id int, period date,
    qty numeric, amount numeric);
INSERT INTO perf188.base_movements
SELECT g, 1 + (g % 20), 1 + (g % 10000),
       DATE '2026-01-01' + (g % 365), 1 + (g % 17), (1 + (g % 997)) / 10.0
FROM generate_series(1, 900000) g;
CREATE TABLE perf188.movements_plain AS SELECT * FROM perf188.base_movements;
CREATE TABLE perf188.movements_indexed AS SELECT * FROM perf188.base_movements;
ANALYZE perf188.movements_plain;
ANALYZE perf188.movements_indexed;
""")

    plain_time, plain_buffers, before_plan = median_query("movements_plain")
    psql("""
CREATE INDEX perf188_movements_wh_product_idx
ON perf188.movements_indexed (warehouse, product_id) INCLUDE (qty, amount);
VACUUM perf188.movements_indexed;
ANALYZE perf188.movements_indexed;
""")
    index_bytes = int(psql(
        "SELECT pg_relation_size('perf188.perf188_movements_wh_product_idx')"))
    indexed_time, indexed_buffers, after_plan = median_query("movements_indexed")

    PLANS.mkdir(parents=True, exist_ok=True)
    (PLANS / "task_188_before.sqlplan").write_text(before_plan + "\n", encoding="utf-8")
    (PLANS / "task_188_after.sqlplan").write_text(after_plan + "\n", encoding="utf-8")

    plain_checksum = psql("""
SELECT count(*) || '|' || sum(qty) || '|' || round(sum(amount), 2)
FROM perf188.movements_plain WHERE warehouse = 7""")
    indexed_checksum = psql("""
SELECT count(*) || '|' || sum(qty) || '|' || round(sum(amount), 2)
FROM perf188.movements_indexed WHERE warehouse = 7""")
    assert plain_checksum == indexed_checksum, (plain_checksum, indexed_checksum)
    assert indexed_buffers * 5 < plain_buffers, (indexed_buffers, plain_buffers)
    assert indexed_time < plain_time, (indexed_time, plain_time)

    plain_writes = []
    indexed_writes = []
    for start in (900001, 1000001, 1100001):
        plain_writes.append(explain_insert("movements_plain", start))
        indexed_writes.append(explain_insert("movements_indexed", start))
    plain_write = statistics.median(plain_writes)
    indexed_write = statistics.median(indexed_writes)
    assert indexed_write > plain_write, (indexed_write, plain_write)

    print(f"[ok] чтение одного склада: {plain_time:.1f} мс/{plain_buffers} буферов -> "
          f"{indexed_time:.1f} мс/{indexed_buffers} буферов; результат по складу совпал")
    print(f"[ok] цена записи 100 000 строк (медиана 3 пакетов): {plain_write:.1f} мс -> "
          f"{indexed_write:.1f} мс; индекс занимает {index_bytes} байт")
    print("[ok] вывод ADR: выигрыш чтения оплачен записью и местом — индекс принимается только для этого профиля запросов")


if __name__ == "__main__":
    main()
