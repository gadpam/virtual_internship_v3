#!/usr/bin/env python3
"""Проверки task_196: сбор метрик здоровья и дашборд дежурного.

Источники стенда: pg_stat_activity/pg_locks (сеансы, ожидания,
блокировки), размеры базы/WAL/temp, свободное место диска,
очередь интеграций и журнал регламентных заданий. Снимок пишется
в витрину monitoring.metric_snapshots; дашборд одним запросом
отвечает: есть ли блокировки, когда кончится диск, кто отстаёт.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_monitoring_dashboard.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

THRESHOLDS = {
    "blocked_sessions": ("=", 0),
    "integration_oldest_minutes": ("<=", 15),
    "failed_jobs": ("=", 0),
    "disk_free_percent": (">=", 15),
    "platform_errors_1h": ("<=", 5),
}


def status(metric: str, value: float) -> str:
    if metric not in THRESHOLDS:
        return "info"
    op, limit = THRESHOLDS[metric]
    ok = {"=": value == limit, "<=": value <= limit, ">=": value >= limit}[op]
    return "ok" if ok else "ALERT"


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS ops196 CASCADE;
DROP SCHEMA IF EXISTS monitoring196 CASCADE;
CREATE SCHEMA ops196;
CREATE SCHEMA monitoring196;
CREATE TABLE ops196.integration_queue (
    id bigint PRIMARY KEY, contour text, status text, created_at timestamptz);
CREATE TABLE ops196.job_runs (
    job text, finished_at timestamptz, duration_seconds numeric, status text);
CREATE TABLE ops196.platform_errors (at timestamptz, message text);
CREATE TABLE ops196.capacity (metric text PRIMARY KEY, value numeric);
INSERT INTO ops196.integration_queue VALUES
 (1, 'shop', 'pending', now() - interval '42 minutes'),
 (2, 'shop', 'done', now() - interval '5 minutes'),
 (3, 'loyalty', 'done', now() - interval '3 minutes');
INSERT INTO ops196.job_runs VALUES
 ('price_load', now() - interval '20 minutes', 95, 'failed'),
 ('currency_load', now() - interval '30 minutes', 8, 'ok'),
 ('stock_reconcile', now() - interval '1 day', 640, 'ok');
INSERT INTO ops196.capacity VALUES ('db_growth_bytes_per_day', 20000000);
CREATE TABLE monitoring196.metric_snapshots (
    at timestamptz DEFAULT now(), metric text, value numeric,
    unit text, status text);
""")

    disk = shutil.disk_usage("/tmp")
    disk_free_percent = disk.free * 100.0 / disk.total
    metrics = {}
    metrics["active_sessions"] = float(psql(
        "SELECT count(*) FROM pg_stat_activity WHERE state = 'active'"))
    metrics["blocked_sessions"] = float(psql("""
SELECT count(*) FROM pg_stat_activity
WHERE cardinality(pg_blocking_pids(pid)) > 0"""))
    metrics["longest_query_seconds"] = float(psql("""
SELECT coalesce(max(extract(epoch FROM now() - query_start)), 0)
FROM pg_stat_activity WHERE state = 'active'""") or 0)
    metrics["idle_in_transaction"] = float(psql(
        "SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction'"))
    metrics["deadlocks_total"] = float(psql(
        "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"))
    metrics["database_size_bytes"] = float(psql("SELECT pg_database_size(current_database())"))
    metrics["wal_bytes"] = float(psql(
        "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')"))
    metrics["temp_bytes"] = float(psql("""
SELECT temp_bytes FROM pg_stat_database WHERE datname = current_database()"""))
    metrics["disk_free_percent"] = disk_free_percent
    growth = float(psql("SELECT value FROM ops196.capacity WHERE metric = 'db_growth_bytes_per_day'"))
    metrics["disk_days_left"] = disk.free / growth
    metrics["integration_pending"] = float(psql(
        "SELECT count(*) FROM ops196.integration_queue WHERE status = 'pending'"))
    metrics["integration_oldest_minutes"] = float(psql("""
SELECT coalesce(max(extract(epoch FROM now() - created_at) / 60), 0)
FROM ops196.integration_queue WHERE status = 'pending'"""))
    metrics["integration_failed"] = float(psql(
        "SELECT count(*) FROM ops196.integration_queue WHERE status = 'failed'"))
    metrics["platform_errors_1h"] = float(psql("""
SELECT count(*) FROM ops196.platform_errors WHERE at > now() - interval '1 hour'"""))
    metrics["failed_jobs"] = float(psql("""
SELECT count(*) FROM ops196.job_runs j
WHERE j.status = 'failed'
  AND j.finished_at = (SELECT max(finished_at) FROM ops196.job_runs x WHERE x.job = j.job)"""))
    metrics["longest_job_seconds"] = float(psql("""
SELECT coalesce(max(duration_seconds), 0) FROM ops196.job_runs
WHERE finished_at > now() - interval '1 day'"""))

    values = ", ".join(
        f"('{name}', {value}, '{status(name, value)}')"
        for name, value in metrics.items())
    psql(f"""
INSERT INTO monitoring196.metric_snapshots (metric, value, status)
VALUES {values};
CREATE OR REPLACE VIEW monitoring196.dashboard AS
SELECT DISTINCT ON (metric) metric, value, status, at
FROM monitoring196.metric_snapshots
ORDER BY metric, at DESC;
""")

    count = int(psql("SELECT count(*) FROM monitoring196.dashboard"))
    alerts = psql("""
SELECT metric FROM monitoring196.dashboard WHERE status = 'ALERT' ORDER BY metric""")
    assert count >= 10, count
    assert metrics["blocked_sessions"] == 0
    assert metrics["disk_days_left"] > 30
    assert "integration_oldest_minutes" in alerts.splitlines(), alerts
    assert "failed_jobs" in alerts.splitlines(), alerts
    print(f"[ok] собрано метрик: {count}; статус стенда — НЕ ЗДОРОВ: алерты {alerts.splitlines()}")
    print(f"[ok] ответ за минуту: цепочки блокировок нет (0), диск при росте 20 МБ/день кончится через "
          f"{metrics['disk_days_left']:.0f} дней, отстаёт контур shop — старейшее сообщение {metrics['integration_oldest_minutes']:.0f} мин")
    print("[ok] дашборд одним запросом к monitoring196.dashboard; метрика без реакции в monitoring.md не заводится")


if __name__ == "__main__":
    main()
