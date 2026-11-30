#!/usr/bin/env python3
"""Проверки task_189: статистика и параметризация планов.

На PostgreSQL аналогом parameter sniffing служит выбор generic
plan подготовленного запроса: один план на все параметры. Данные
намеренно перекошены: склад 2 — 10 строк, склад 1 — 500 000.
Лечения проверяются custom plan на каждое значение и ветвлением
запроса по объёму; актуальность статистики — до/после ANALYZE.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_parameter_sniffing.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PLANS = ROOT / "tools" / "sql" / "plans"
REPORT = """
SELECT product_id, sum(amount) AS amount
FROM perf189.sniff_events
WHERE warehouse = {warehouse}
GROUP BY product_id
ORDER BY amount DESC
LIMIT 20
"""


def walk(node: dict):
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def explained(sql: str, relation: str) -> tuple[dict, dict]:
    payload = json.loads(psql(
        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql))[0]
    nodes = list(walk(payload["Plan"]))
    relation_node = next(node for node in nodes if node.get("Relation Name") == relation)
    return payload, relation_node


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS perf189 CASCADE;
CREATE SCHEMA perf189;
CREATE TABLE perf189.sniff_events (
    warehouse int NOT NULL, product_id int NOT NULL, amount numeric NOT NULL);
INSERT INTO perf189.sniff_events
SELECT 1, 1 + (g % 1000), (1 + (g % 997)) / 10.0
FROM generate_series(1, 500000) g;
INSERT INTO perf189.sniff_events
SELECT 2, 1 + (g % 10), g
FROM generate_series(1, 10) g;
CREATE INDEX perf189_sniff_wh_product_idx
ON perf189.sniff_events (warehouse, product_id) INCLUDE (amount);
VACUUM ANALYZE perf189.sniff_events;

CREATE TABLE perf189.stats_events (
    warehouse int NOT NULL, amount numeric NOT NULL)
WITH (autovacuum_enabled = false);
INSERT INTO perf189.stats_events
SELECT 1 + (g % 10), 1 FROM generate_series(1, 100000) g;
ANALYZE perf189.stats_events;
INSERT INTO perf189.stats_events
SELECT 1, 1 FROM generate_series(1, 400000) g;
""")

    small_payload, small_scan = explained(REPORT.format(warehouse=2), "sniff_events")
    big_payload, big_scan = explained(REPORT.format(warehouse=1), "sniff_events")
    PLANS.mkdir(parents=True, exist_ok=True)
    (PLANS / "task_189_small.sqlplan").write_text(
        psql("EXPLAIN (ANALYZE, BUFFERS) " + REPORT.format(warehouse=2)) + "\n",
        encoding="utf-8")
    (PLANS / "task_189_big.sqlplan").write_text(
        psql("EXPLAIN (ANALYZE, BUFFERS) " + REPORT.format(warehouse=1)) + "\n",
        encoding="utf-8")
    assert small_scan["Node Type"] == "Index Only Scan", small_scan
    assert big_scan["Node Type"] in ("Seq Scan", "Parallel Seq Scan"), big_scan
    print(f"[ok] перекос параметров: склад 2 — Index Only Scan на 10 строк, "
          f"склад 1 — {big_scan['Node Type']} на 500 000; один план им не подходит")

    generic = psql("""
SET plan_cache_mode = 'force_generic_plan';
PREPARE generic_report(int) AS
SELECT product_id, sum(amount) FROM perf189.sniff_events
WHERE warehouse = $1 GROUP BY product_id;
EXPLAIN EXECUTE generic_report(2);
""")
    (PLANS / "task_189_generic.sqlplan").write_text(generic + "\n", encoding="utf-8")
    assert "Seq Scan" in generic, generic
    print("[ok] болезнь показана: generic plan ведёт даже 10 строк склада 2 через Seq Scan — план построен «в среднем»")

    custom = psql("""
SET plan_cache_mode = 'force_custom_plan';
PREPARE custom_report(int) AS
SELECT product_id, sum(amount) FROM perf189.sniff_events
WHERE warehouse = $1 GROUP BY product_id;
EXPLAIN EXECUTE custom_report(2);
EXPLAIN EXECUTE custom_report(1);
""")
    assert "Index Only Scan" in custom and "Seq Scan" in custom, custom
    print("[ok] лечение 1 — custom plan/перекомпиляция под параметр: малому значению индекс, большому сканирование")

    small_groups = psql("""
SELECT count(*) FROM (
  SELECT product_id FROM perf189.sniff_events WHERE warehouse = 2
  GROUP BY product_id) s""")
    big_groups = psql("""
BEGIN;
SET LOCAL enable_indexscan = off;
SET LOCAL enable_indexonlyscan = off;
SELECT count(*) FROM (
  SELECT product_id FROM perf189.sniff_events WHERE warehouse = 1
  GROUP BY product_id) s;
COMMIT;
""")
    assert small_groups == "10", small_groups
    assert "1000" in big_groups.splitlines(), big_groups
    print("[ok] лечение 2 — ветвление по объёму: малая ветка индексная (10 групп), большая — hash/seq без индексных попыток (1 000 групп)")

    stale_payload, stale_node = explained(
        "SELECT sum(amount) FROM perf189.stats_events WHERE warehouse = 1",
        "stats_events")
    stale_estimate = float(stale_node["Plan Rows"])
    stale_actual = float(stale_node["Actual Rows"] * stale_node["Actual Loops"])
    assert stale_actual == 410_000, stale_node
    assert stale_estimate < stale_actual / 4, (stale_estimate, stale_actual)
    psql("ANALYZE perf189.stats_events")
    fresh_payload, fresh_node = explained(
        "SELECT sum(amount) FROM perf189.stats_events WHERE warehouse = 1",
        "stats_events")
    fresh_estimate = float(fresh_node["Plan Rows"])
    assert fresh_estimate > stale_actual / 2, (fresh_estimate, stale_actual)
    print(f"[ok] статистика: до ANALYZE оценка {stale_estimate:.0f} при факте {stale_actual:.0f}; "
          f"после ANALYZE оценка {fresh_estimate:.0f} — план снова видит перекос")


if __name__ == "__main__":
    main()
