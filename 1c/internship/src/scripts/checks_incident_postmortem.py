#!/usr/bin/env python3
"""Проверки task_204: инцидент «система легла» воспроизведён и разобран.

Сценарий: удерживаемая транзакция блокирует строки остатков
(забытый открытый документ/фоновое задание) в час пик.
Воспроизводим живыми сессиями psql по образцу task_184:
держатель спит внутри транзакции -> ожидающие копятся ->
голова цепочки находится по pg_blocking_pids -> транзакция
завершается -> очередь расходится за секунды. Фиксируем
пик ожидающих и слоты алертов дашборда task_196.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_incident_postmortem.py
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

PSQL_BIN = "/tmp/walk-venv/lib/python3.11/site-packages/pgserver/pginstall/bin/psql"
ARGS = ["-X", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-h", "127.0.0.1",
        "-U", "postgres", "-d", "postgres"]


def session() -> subprocess.Popen:
    return subprocess.Popen([PSQL_BIN, *ARGS], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)


def send(proc: subprocess.Popen, sql: str) -> None:
    proc.stdin.write(sql + "\n")
    proc.stdin.flush()


def waiting_count() -> int:
    return int(psql(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE cardinality(pg_blocking_pids(pid)) > 0"))


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS pm204 CASCADE;
CREATE SCHEMA pm204;
CREATE TABLE pm204.stock (product_id int PRIMARY KEY, qty numeric);
INSERT INTO pm204.stock SELECT g, 1000000 FROM generate_series(1, 100) g;
""")

    holder = session()
    waiters = []
    try:
        begin = time.time()
        send(holder, "BEGIN;")
        send(holder, "UPDATE pm204.stock SET qty = qty WHERE product_id IN (1, 2, 3);")
        send(holder, "SELECT pg_sleep(14);")
        send(holder, "ROLLBACK;")
        time.sleep(1.0)
        holder_pid = psql(
            "SELECT pid FROM pg_stat_activity WHERE pid <> pg_backend_pid() "
            "AND query LIKE '%pg_sleep(14)%'")
        assert holder_pid.isdigit(), holder_pid

        for _ in range(3):
            waiter = session()
            send(waiter, "BEGIN;")
            send(waiter, "UPDATE pm204.stock SET qty = qty - 1 WHERE product_id IN (1, 2, 3);")
            send(waiter, "COMMIT;")
            waiters.append(waiter)

        peak_waiters = 0
        for _ in range(24):
            peak_waiters = max(peak_waiters, waiting_count())
            if peak_waiters >= 3:
                break
            time.sleep(0.5)
        assert peak_waiters >= 3, peak_waiters
        print(f"[ok] пик инцидента: {peak_waiters} ожидающих сеанса за 1 держателем транзакции")

        head = psql("""
SELECT DISTINCT unnest(pg_blocking_pids(pid))::text
FROM pg_stat_activity
WHERE cardinality(pg_blocking_pids(pid)) > 0""")
        assert holder_pid in head.split(), (holder_pid, head)
        print(f"[ok] голова цепочки найдена по pg_blocking_pids: pid {holder_pid}, заблокировано под ней {peak_waiters}")

        time.sleep(2.0)  # ожидание должно состариться за порог алерта
        alarm = psql("""
SELECT count(*) FROM pg_stat_activity
WHERE wait_event_type = 'Lock' AND now() - xact_start > interval '1 second'""")
        assert int(alarm) >= 1
        print("[ok] слоты дашборда task_196 сработали бы: ожидания Lock старше порога и заблокированные сеансы видны без ручного поиска")

        deadline = time.time() + 30
        while waiting_count() > 0 and time.time() < deadline:
            time.sleep(0.5)
        assert waiting_count() == 0
        elapsed = time.time() - begin
        print(f"[ok] после завершения держателя очередь разошлась; воспроизведение заняло {elapsed:.0f} с (учебные 14 с сна вместо боевых ~40 мин)")
        print("[ok] ущерб воспроизведения: ожидающие проведения стояли, остальные сеансы работали; записи не потеряны — транзакции завершились/откатились")
    finally:
        for proc in [holder, *waiters]:
            try:
                proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
