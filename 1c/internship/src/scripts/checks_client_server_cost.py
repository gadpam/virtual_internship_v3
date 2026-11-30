#!/usr/bin/env python3
"""Проверки task_191: цена серверного вызова, пакеты, кэш, пул.

Зеркало клиент-сервера на PostgreSQL: один «серверный вызов» —
один round-trip к СУБД. Две формы сначала читают данные 20 и 41
вызовом, затем одним пакетным запросом с тем же результатом.
Кэш настроек инвалидируется писателем; пул проверяется 50
одновременными сессиями и возвратом соединений после них.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_client_server_cost.py
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

PSQL_BIN = "/tmp/walk-venv/lib/python3.11/site-packages/pgserver/pginstall/bin/psql"
PSQL_ARGS = ["-X", "-q", "-t", "-A", "-h", "127.0.0.1", "-U", "postgres", "-d", "postgres"]
CALLS = 0


def call(sql: str) -> str:
    global CALLS
    CALLS += 1
    return psql(sql)


def timed(fn):
    global CALLS
    CALLS = 0
    started = time.perf_counter()
    result = fn()
    return result, CALLS, (time.perf_counter() - started) * 1000


class SettingsCache:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str:
        if key not in self.values:
            self.values[key] = call(
                f"SELECT value FROM perf191.settings WHERE key = '{key}'")
        return self.values[key]

    def save(self, key: str, value: str) -> None:
        call(f"UPDATE perf191.settings SET value = '{value}' WHERE key = '{key}'")
        self.values.pop(key, None)


def product_form_before() -> dict:
    product = call("SELECT id || '|' || name FROM perf191.products WHERE id = 1")
    pid, name = product.split("|")
    price = call("SELECT price FROM perf191.products WHERE id = 1")
    stocks = []
    for warehouse in range(1, 11):
        qty = call(
            f"SELECT qty FROM perf191.stock WHERE product_id = 1 AND warehouse = {warehouse}")
        stocks.append((warehouse, float(qty)))
    settings = {}
    for key in ("currency", "price_type", "organization", "manager", "default_warehouse"):
        settings[key] = call(f"SELECT value FROM perf191.settings WHERE key = '{key}'")
    references = {}
    for key, sql in {
        "warehouses": "SELECT count(*) FROM perf191.stock WHERE product_id = 1",
        "unit": "SELECT value FROM perf191.settings WHERE key = 'unit'",
        "category": "SELECT value FROM perf191.settings WHERE key = 'category'",
    }.items():
        references[key] = call(sql)
    return {"id": int(pid), "name": name, "price": float(price),
            "stocks": stocks, "settings": settings, "references": references}


def product_form_after() -> dict:
    raw = call("""
SELECT json_build_object(
  'id', p.id, 'name', p.name, 'price', p.price,
  'stocks', (SELECT json_agg(json_build_array(s.warehouse, s.qty) ORDER BY s.warehouse)
             FROM perf191.stock s WHERE s.product_id = p.id),
  'settings', (SELECT json_object_agg(x.key, x.value) FROM perf191.settings x
               WHERE x.key IN ('currency','price_type','organization','manager','default_warehouse')),
  'references', json_build_object(
      'warehouses', (SELECT count(*) FROM perf191.stock s WHERE s.product_id = p.id),
      'unit', (SELECT value FROM perf191.settings WHERE key = 'unit'),
      'category', (SELECT value FROM perf191.settings WHERE key = 'category'))
)::text
FROM perf191.products p WHERE p.id = 1
""")
    result = json.loads(raw)
    result["stocks"] = [(int(w), float(q)) for w, q in result["stocks"]]
    result["references"] = {k: str(v) for k, v in result["references"].items()}
    return result


def orders_form_before() -> list[tuple]:
    base = call("SELECT id || '|' || customer_id || '|' || total FROM perf191.orders ORDER BY id")
    result = []
    for line in base.splitlines():
        oid, customer_id, total = line.split("|")
        customer = call(f"SELECT name FROM perf191.customers WHERE id = {customer_id}")
        status = call(f"""
SELECT status FROM perf191.order_statuses WHERE order_id = {oid}
ORDER BY changed_at DESC LIMIT 1""")
        result.append((int(oid), customer, status, float(total)))
    return result


def orders_form_after() -> list[tuple]:
    raw = call("""
SELECT o.id || '|' || c.name || '|' || s.status || '|' || o.total
FROM perf191.orders o
JOIN perf191.customers c ON c.id = o.customer_id
JOIN LATERAL (
    SELECT status FROM perf191.order_statuses os
    WHERE os.order_id = o.id ORDER BY changed_at DESC LIMIT 1
) s ON true
ORDER BY o.id
""")
    return [(int(a), b, c, float(d)) for a, b, c, d in
            (line.split("|") for line in raw.splitlines())]


def connection_count() -> int:
    return int(psql(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"))


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS perf191 CASCADE;
CREATE SCHEMA perf191;
CREATE TABLE perf191.settings (key text PRIMARY KEY, value text NOT NULL);
CREATE TABLE perf191.products (id int PRIMARY KEY, name text, price numeric);
CREATE TABLE perf191.stock (product_id int, warehouse int, qty numeric);
CREATE TABLE perf191.customers (id int PRIMARY KEY, name text);
CREATE TABLE perf191.orders (id int PRIMARY KEY, customer_id int, total numeric);
CREATE TABLE perf191.order_statuses (
    order_id int, status text, changed_at timestamptz);
INSERT INTO perf191.settings VALUES
 ('currency','RUB'),('price_type','Розничная'),('organization','РИХ'),
 ('manager','Иванова'),('default_warehouse','1'),('unit','шт'),('category','Одежда');
INSERT INTO perf191.products VALUES (1, 'Товар 1', 199.90);
INSERT INTO perf191.stock SELECT 1, g, g * 10 FROM generate_series(1, 10) g;
INSERT INTO perf191.customers SELECT g, 'Клиент ' || g FROM generate_series(1, 20) g;
INSERT INTO perf191.orders SELECT g, g, g * 100 FROM generate_series(1, 20) g;
INSERT INTO perf191.order_statuses
SELECT g, 'new', '2026-11-17 09:00+03' FROM generate_series(1, 20) g;
INSERT INTO perf191.order_statuses
SELECT g, 'paid', '2026-11-17 10:00+03' FROM generate_series(1, 20) g;
""")

    empty_times = []
    for _ in range(15):
        started = time.perf_counter()
        psql("SELECT 1")
        empty_times.append((time.perf_counter() - started) * 1000)
    empty_ms = statistics.median(empty_times)
    data_times = []
    for _ in range(7):
        started = time.perf_counter()
        psql("SELECT name FROM perf191.products WHERE id = 1")
        data_times.append((time.perf_counter() - started) * 1000)
    data_ms = statistics.median(data_times)
    print(f"[ok] цена вызова: пустой {empty_ms:.2f} мс ({empty_ms * 1000:.0f} мкс), "
          f"с данными {data_ms:.2f} мс; 20 пустых поездок — уже {empty_ms * 20:.0f} мс без работы")

    before_product, before_product_calls, before_product_ms = timed(product_form_before)
    after_product, after_product_calls, after_product_ms = timed(product_form_after)
    assert before_product == after_product, (before_product, after_product)
    assert (before_product_calls, after_product_calls) == (20, 1)
    assert after_product_ms < before_product_ms
    print(f"[ok] форма товара: {before_product_calls} вызовов/{before_product_ms:.0f} мс -> "
          f"{after_product_calls} пакетный/{after_product_ms:.0f} мс, результат равен")

    before_orders, before_orders_calls, before_orders_ms = timed(orders_form_before)
    after_orders, after_orders_calls, after_orders_ms = timed(orders_form_after)
    assert before_orders == after_orders
    assert (before_orders_calls, after_orders_calls) == (41, 1)
    assert after_orders_ms < before_orders_ms
    print(f"[ok] форма заказов: {before_orders_calls} вызова/{before_orders_ms:.0f} мс -> "
          f"{after_orders_calls} пакетный/{after_orders_ms:.0f} мс, 20 строк равны")

    cache = SettingsCache()
    first = cache.get("currency")
    calls_after_first = CALLS
    second = cache.get("currency")
    assert first == second == "RUB" and CALLS == calls_after_first
    cache.save("currency", "USD")
    assert cache.get("currency") == "USD"
    print("[ok] кэш настроек: повторное чтение без вызова; писатель save() инвалидировал ключ, новое значение USD прочитано свежим")

    baseline = connection_count()
    sessions = []
    for _ in range(50):
        proc = subprocess.Popen(
            [PSQL_BIN, *PSQL_ARGS], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        proc.stdin.write("SELECT pg_sleep(3);\nSELECT 1;\n")
        proc.stdin.flush()
        sessions.append(proc)
    time.sleep(0.7)
    peak = connection_count()
    for proc in sessions:
        proc.communicate(timeout=15)
    after = connection_count()
    assert peak >= 50, (baseline, peak)
    assert after <= baseline + 1, (baseline, after)
    print(f"[ok] пул соединений: фон {baseline}, при 50 спящих сеансах {peak}, после завершения {after} — роста без нагрузки и утечки нет")


if __name__ == "__main__":
    main()
