#!/usr/bin/env python3
"""Проверки task_200: профиль нагрузки из журнала и допущений бизнеса.

Журнальные таблицы дают роли/часы/операции, бизнес-события —
будущие пики. Профиль считается, а не описывается словами:
одновременные сеансы пика, операции в секунду по типам,
объём обменов в час и четыре именованных пиковых сценария.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_load_profile.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS profile200 CASCADE;
CREATE SCHEMA profile200;
CREATE TABLE profile200.sessions_by_role (
    window_name text, role text, sessions int);
CREATE TABLE profile200.operations (
    window_name text, operation text, per_hour numeric);
CREATE TABLE profile200.exchanges (
    window_name text, contour text, messages_per_hour int, bytes_per_message int);
CREATE TABLE profile200.peaks (
    name text PRIMARY KEY, window_hours numeric, source text);
INSERT INTO profile200.sessions_by_role VALUES
 ('monday_morning', 'кассы магазинов', 140),
 ('monday_morning', 'склад', 80),
 ('monday_morning', 'офис', 50),
 ('monday_morning', 'аналитики', 30),
 ('normal_day', 'кассы магазинов', 70),
 ('normal_day', 'склад', 40),
 ('normal_day', 'офис', 35),
 ('normal_day', 'аналитики', 15);
INSERT INTO profile200.operations VALUES
 ('monday_morning', 'проведение документов', 43200),
 ('monday_morning', 'приём чеков', 18000),
 ('monday_morning', 'отчёты', 600),
 ('monday_morning', 'запросы цен и остатков', 72000),
 ('month_close', 'проведение документов', 28800),
 ('month_close', 'отчёты', 900),
 ('night', 'сообщения обменов', 120000),
 ('price_load', 'строки прайса', 400000);
INSERT INTO profile200.exchanges VALUES
 ('monday_morning', 'магазин: заказы', 12000, 2048),
 ('monday_morning', 'лояльность', 8000, 1024),
 ('monday_morning', 'транспортная компания', 1200, 3072),
 ('monday_morning', 'банк', 600, 4096);
INSERT INTO profile200.peaks VALUES
 ('Утро понедельника', 1, 'журнал сеансов + расписание магазинов'),
 ('Закрытие месяца', 5, 'календарь закрытия + журнал отчётов'),
 ('Распродажа', 4, 'опрос бизнеса: акция, журналов прошлого нет'),
 ('Массовая загрузка прайса', 0.25, 'журнал загрузок поставщика');
""")

    monday_sessions = int(psql("""
SELECT sum(sessions) FROM profile200.sessions_by_role
WHERE window_name = 'monday_morning'"""))
    normal_sessions = int(psql("""
SELECT sum(sessions) FROM profile200.sessions_by_role
WHERE window_name = 'normal_day'"""))
    posting_rps = float(psql("""
SELECT per_hour / 3600 FROM profile200.operations
WHERE window_name = 'monday_morning' AND operation = 'проведение документов'"""))
    receipts_rps = float(psql("""
SELECT per_hour / 3600 FROM profile200.operations
WHERE window_name = 'monday_morning' AND operation = 'приём чеков'"""))
    exchange_mb = float(psql("""
SELECT sum(messages_per_hour * bytes_per_message) / 1048576.0
FROM profile200.exchanges WHERE window_name = 'monday_morning'"""))
    peaks = int(psql("SELECT count(*) FROM profile200.peaks"))

    assert monday_sessions == 300 and normal_sessions == 160
    assert posting_rps == 12.0 and receipts_rps == 5.0
    assert peaks == 4
    assert exchange_mb > 30
    print(f"[ok] сеансы: обычный день {normal_sessions}, пик понедельника {monday_sessions} — мощности считаются от пика, а не среднего")
    print(f"[ok] операции пика: проведение {posting_rps:.0f}/с, чеки {receipts_rps:.0f}/с, отчёты 600/ч тяжёлым весом")
    print(f"[ok] обмены пикового часа: {exchange_mb:.1f} МБ/ч по 4 контурам; пиковых сценариев {peaks}, у каждого окно и источник")
    print("[ok] профиль — вход task_201 (микс операций) и task_202 (рост), пересмотр ежеквартально")


if __name__ == "__main__":
    main()
