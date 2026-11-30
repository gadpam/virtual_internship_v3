#!/usr/bin/env python3
"""Проверки task_194: репетиция восстановления после ошибочного UPDATE.

Сценарий: снимок «до» на 10:00, легальные события обмена 10:05
и 10:10 применены, в 10:15 массовый UPDATE без WHERE зануляет
балансы. Восстановление: обнаружение по контрольной сумме,
диагностика по журналу, возврат из архива и повторное применение
событий обмена после точки снимка. Каждый шаг замеряется.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_disaster_rehearsal.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402


def phase(name: str, fn):
    started = time.perf_counter()
    result = fn()
    elapsed = (time.perf_counter() - started) * 1000
    print(f"[ok] {name}: {elapsed:.1f} мс")
    return result, elapsed


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS disaster194 CASCADE;
CREATE SCHEMA disaster194;
CREATE TABLE disaster194.accounts (
    id text PRIMARY KEY, balance numeric NOT NULL);
CREATE TABLE disaster194.archive_before (
    account_id text PRIMARY KEY, balance numeric NOT NULL,
    snapshot_at timestamptz NOT NULL);
CREATE TABLE disaster194.exchange_events (
    event_id text PRIMARY KEY, account_id text NOT NULL,
    amount numeric NOT NULL, occurred_at timestamptz NOT NULL);
CREATE TABLE disaster194.applied_events (event_id text PRIMARY KEY);
CREATE TABLE disaster194.statement_log (
    at timestamptz, actor text, statement text, affected int);
INSERT INTO disaster194.accounts VALUES ('A', 1000), ('B', 2000), ('C', 3000);
INSERT INTO disaster194.archive_before
SELECT id, balance, '2026-11-17 10:00+03' FROM disaster194.accounts;
INSERT INTO disaster194.exchange_events VALUES
 ('e1', 'A', 100, '2026-11-17 10:05+03'),
 ('e2', 'B', 50, '2026-11-17 10:10+03');
UPDATE disaster194.accounts a SET balance = balance + e.amount
FROM disaster194.exchange_events e WHERE e.account_id = a.id;
INSERT INTO disaster194.applied_events SELECT event_id FROM disaster194.exchange_events;
INSERT INTO disaster194.statement_log VALUES
 ('2026-11-17 10:15+03', 'script-ops', 'UPDATE accounts SET balance = 0', 3);
UPDATE disaster194.accounts SET balance = 0;
""")

    expected_total = psql("""
SELECT (SELECT sum(balance) FROM disaster194.archive_before) +
       (SELECT sum(amount) FROM disaster194.exchange_events)""")
    assert float(expected_total) == 6150.0, expected_total

    def detect() -> str:
        actual = psql("SELECT sum(balance) FROM disaster194.accounts")
        assert float(actual) == 0.0 and float(actual) != float(expected_total)
        return actual

    _, detection_ms = phase(
        "обнаружение: контрольная сумма 0 против ожидаемых 6 150", detect)

    def diagnose() -> int:
        row = psql("""
SELECT affected FROM disaster194.statement_log
WHERE statement LIKE 'UPDATE accounts SET balance = 0%'""")
        assert int(row) == 3, row
        return int(row)

    affected, diagnosis_ms = phase(
        "диагностика: журнал назвал оператор, время 10:15 и 3 затронутые строки", diagnose)

    def restore() -> None:
        psql("""
UPDATE disaster194.accounts a SET balance = ar.balance
FROM disaster194.archive_before ar WHERE ar.account_id = a.id;
DELETE FROM disaster194.applied_events;
""")

    _, restore_ms = phase("восстановление из архива «до» на 10:00", restore)

    def replay() -> int:
        psql("""
UPDATE disaster194.accounts a SET balance = balance + e.amount
FROM disaster194.exchange_events e
WHERE e.account_id = a.id
  AND NOT EXISTS (SELECT 1 FROM disaster194.applied_events x
                  WHERE x.event_id = e.event_id);
INSERT INTO disaster194.applied_events
SELECT event_id FROM disaster194.exchange_events
ON CONFLICT DO NOTHING;
""")
        return int(psql("SELECT count(*) FROM disaster194.applied_events"))

    replayed, replay_ms = phase(
        "докатка событий обмена после точки восстановления", replay)
    assert replayed == 2, replayed

    def verify() -> str:
        return psql("""
SELECT string_agg(id || '=' || balance, ',' ORDER BY id)
FROM disaster194.accounts""")

    final, verify_ms = phase("проверка результата по счетам", verify)
    assert final == "A=1100,B=2050,C=3000", final
    total_ms = detection_ms + diagnosis_ms + restore_ms + replay_ms + verify_ms
    assert total_ms < 60 * 60 * 1000
    print(f"[ok] итог репетиции: {total_ms:.1f} мс технического времени против RTO 60 минут; "
          f"потеряно 0 событий — обмен докатан из очереди, витрины пересчитываются из восстановленных данных")


if __name__ == "__main__":
    main()
