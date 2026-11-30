#!/usr/bin/env python3
"""Проверки task_187: чтение фактических планов выполнения.

Три запроса одного стенда PostgreSQL: быстрый поиск по ключу,
среднее соединение и тяжёлая агрегация миллиона строк. Планы
сохраняются как артефакты в tools/sql/plans, а утверждения
проверяют операторов и фактические строки, а не «было быстро».

Запуск: src/scripts/.venv/bin/python src/scripts/checks_execution_plans.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PLANS = ROOT / "tools" / "sql" / "plans"

QUERIES = {
    "fast": """
SELECT id, sku, name FROM perf187.products WHERE id = 4242
""",
    "medium": """
SELECT p.category, sum(m.amount) AS amount
FROM perf187.movements m
JOIN perf187.products p ON p.id = m.product_id
WHERE m.warehouse = 7 AND p.category = 'Категория-7'
GROUP BY p.category
""",
    "heavy": """
SELECT m.warehouse, m.product_id, sum(m.qty) AS qty, sum(m.amount) AS amount
FROM perf187.movements m
GROUP BY m.warehouse, m.product_id
ORDER BY amount DESC
LIMIT 20
""",
}


def explain_json(sql: str) -> dict:
    raw = psql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
    return json.loads(raw)[0]


def explain_text(sql: str) -> str:
    return psql("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + sql)


def walk(node: dict):
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def summary(name: str, payload: dict) -> dict:
    plan = payload["Plan"]
    nodes = list(walk(plan))
    operators = [node["Node Type"] for node in nodes]
    widest = max(
        nodes,
        key=lambda node: node.get("Actual Rows", 0) * node.get("Actual Loops", 1),
    )
    main_scan = next(
        (node for node in nodes if node["Node Type"] in (
            "Seq Scan", "Parallel Seq Scan", "Index Scan", "Index Only Scan")),
        {},
    )
    return {
        "name": name,
        "execution_ms": round(float(payload["Execution Time"]), 3),
        "operators": operators,
        "widest_node": widest.get("Node Type", ""),
        "widest_rows": int(
            widest.get("Actual Rows", 0) * widest.get("Actual Loops", 1)),
        "scan": main_scan.get("Node Type", ""),
        "scan_rows": int(
            main_scan.get("Actual Rows", 0) * main_scan.get("Actual Loops", 1)),
        "total_cost": float(plan.get("Total Cost", 0)),
    }


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS perf187 CASCADE;
CREATE SCHEMA perf187;
CREATE TABLE perf187.products (
    id int PRIMARY KEY,
    sku text NOT NULL,
    name text NOT NULL,
    category text NOT NULL
);
CREATE TABLE perf187.movements (
    id bigint PRIMARY KEY,
    warehouse int NOT NULL,
    product_id int NOT NULL,
    period date NOT NULL,
    qty numeric NOT NULL,
    amount numeric NOT NULL
);
INSERT INTO perf187.products
SELECT g, 'SKU-' || g, 'Товар ' || g, 'Категория-' || (g % 10)
FROM generate_series(1, 10000) g;
INSERT INTO perf187.movements
SELECT g,
       1 + (g % 20),
       1 + (g % 10000),
       DATE '2026-01-01' + (g % 365),
       1 + (g % 17),
       (1 + (g % 997)) / 10.0
FROM generate_series(1, 1000000) g;
ANALYZE perf187.products;
ANALYZE perf187.movements;
""")

    results = {}
    PLANS.mkdir(parents=True, exist_ok=True)
    for name, sql in QUERIES.items():
        payload = explain_json(sql)
        results[name] = summary(name, payload)
        (PLANS / f"task_187_{name}.sqlplan").write_text(
            explain_text(sql) + "\n", encoding="utf-8")

    fast = results["fast"]
    medium = results["medium"]
    heavy = results["heavy"]

    assert fast["scan"] == "Index Scan" and fast["widest_rows"] == 1, fast
    assert any(op in medium["operators"] for op in ("Hash Join", "Merge Join", "Nested Loop")), medium
    assert medium["scan"] in ("Seq Scan", "Parallel Seq Scan"), medium
    assert heavy["widest_rows"] >= 999_000, heavy
    assert "Aggregate" in " ".join(heavy["operators"]), heavy
    assert any(op == "Sort" for op in heavy["operators"]), heavy

    print(f"[ok] быстрый запрос: {fast['scan']}, 1 строка, {fast['execution_ms']} мс — поиск по ключу не читает таблицу целиком")
    print(f"[ok] средний запрос: соединение {', '.join(medium['operators'])}, {medium['scan']} движений — цена фильтра без индекса")
    print(f"[ok] тяжёлый запрос: вход агрегации {heavy['widest_rows']} строк, операторы {', '.join(heavy['operators'])}, {heavy['execution_ms']} мс")
    print("[ok] гипотеза task_188: покрывающий индекс (warehouse, product_id) INCLUDE (qty, amount) должен убрать полное сканирование и часть сортировки; цена записи будет замерена отдельно")


if __name__ == "__main__":
    main()
