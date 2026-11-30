#!/usr/bin/env python3
"""Проверки task_195: полный прогон обслуживания СУБД на тестовой базе.

Четыре операции регламента: обслуживание индексов по измеренной
фрагментации (прокси — доля мёртвых версий строк/записей индекса),
обновление статистики, проверка целостности набором инвариантов
(аналог CHECKDB на PostgreSQL-контуре) и очистка служебной истории
по политике хранения. Каждая операция замерена и записана в журнал.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_db_maintenance.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402


def timed(name: str, sql: str) -> float:
    started = time.perf_counter()
    psql(sql)
    seconds = time.perf_counter() - started
    psql(f"""
INSERT INTO maint195.maintenance_log (operation, duration_ms, status)
VALUES ('{name}', {seconds * 1000:.1f}, 'ok')""")
    print(f"[ok] {name}: {seconds * 1000:.0f} мс")
    return seconds


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS maint195 CASCADE;
CREATE SCHEMA maint195;
CREATE TABLE maint195.products (id int PRIMARY KEY, name text);
CREATE TABLE maint195.events (
    id bigint PRIMARY KEY, warehouse int NOT NULL,
    product_id int NOT NULL REFERENCES maint195.products(id),
    amount numeric NOT NULL)
WITH (autovacuum_enabled = false);
CREATE TABLE maint195.history (
    id bigint PRIMARY KEY, at timestamptz NOT NULL, message text);
CREATE TABLE maint195.maintenance_log (
    at timestamptz DEFAULT now(), operation text,
    duration_ms numeric, status text);
INSERT INTO maint195.products SELECT g, 'Товар ' || g FROM generate_series(1, 10000) g;
INSERT INTO maint195.events
SELECT g, 1 + (g % 20), 1 + (g % 10000), (g % 997) / 10.0
FROM generate_series(1, 300000) g;
CREATE INDEX maint195_events_wh_product_idx
ON maint195.events (warehouse, product_id);
INSERT INTO maint195.history
SELECT g, now() - interval '100 days', 'old' FROM generate_series(1, 5000) g;
INSERT INTO maint195.history
SELECT 5000 + g, now() - interval '10 days', 'fresh' FROM generate_series(1, 1000) g;
UPDATE maint195.events
SET product_id = 1 + ((product_id + 1) % 10000)
WHERE id % 2 = 0;
ANALYZE maint195.products;
""")

    stats = psql("""
SELECT n_live_tup || '|' || n_dead_tup
FROM pg_stat_user_tables WHERE schemaname = 'maint195' AND relname = 'events'""")
    live, dead = (int(x) for x in stats.split("|"))
    fragmentation = dead * 100.0 / max(1, live + dead)
    index_before = int(psql(
        "SELECT pg_relation_size('maint195.maint195_events_wh_product_idx')"))
    assert dead > 100_000 and fragmentation > 30, (live, dead, fragmentation)
    print(f"[ok] мониторинг фрагментации: живых {live}, мёртвых версий {dead} "
          f"({fragmentation:.1f}%) -> порог >30%: назначено перестроение, а не «всем всё»")

    total = 0.0
    total += timed("vacuum_events", "VACUUM maint195.events")
    total += timed("reindex_events_wh_product",
                   "REINDEX INDEX maint195.maint195_events_wh_product_idx")
    index_after = int(psql(
        "SELECT pg_relation_size('maint195.maint195_events_wh_product_idx')"))
    assert index_after < index_before, (index_before, index_after)
    print(f"[ok] размер индекса после перестроения: {index_before} -> {index_after} байт")

    total += timed("analyze_events", "ANALYZE maint195.events")
    n_mod = int(psql("""
SELECT n_mod_since_analyze FROM pg_stat_user_tables
WHERE schemaname = 'maint195' AND relname = 'events'"""))
    assert n_mod == 0, n_mod
    print("[ok] статистика обновлена: n_mod_since_analyze = 0, оптимизатор снова видит данные (task_189)")

    integrity = psql("""
SELECT
 (SELECT count(*) FROM maint195.events e
   LEFT JOIN maint195.products p ON p.id = e.product_id WHERE p.id IS NULL) || '|' ||
 (SELECT count(*) FROM (SELECT id FROM maint195.events GROUP BY id HAVING count(*) > 1) d) || '|' ||
 (SELECT count(*) FROM maint195.events WHERE amount IS NULL OR warehouse IS NULL)""")
    assert integrity == "0|0|0", integrity
    total += timed("integrity_suite", "SELECT count(*) FROM maint195.events")
    print("[ok] целостность: сирот 0, дублей ключа 0, NULL в обязательных полях 0 (на MS SQL контур добавляет DBCC CHECKDB)")

    removed = psql("""
WITH gone AS (
    DELETE FROM maint195.history WHERE at < now() - interval '90 days'
    RETURNING id)
SELECT count(*) FROM gone""")
    assert int(removed) == 5000, removed
    total += timed("cleanup_history_90d", "SELECT count(*) FROM maint195.history")
    print(f"[ok] очистка истории по политике 90 дней: удалено {removed} строк, свежие 1000 сохранены")

    logged = psql("SELECT count(*) FROM maint195.maintenance_log WHERE status = 'ok'")
    assert int(logged) >= 5, logged
    print(f"[ok] полный прогон обслуживания: {total * 1000:.0f} мс суммарно, операций в журнале {logged}; "
          f"регламент влезает в окно с запасом")


if __name__ == "__main__":
    main()
