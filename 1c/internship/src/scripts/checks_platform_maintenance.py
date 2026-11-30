#!/usr/bin/env python3
"""Проверки task_197: обслуживание учебной копии базы (аналог ТИИ).

На копии намеренно созданы находки: 3 битые ссылки, итоги двух
регистров расходятся с движениями, помеченные объекты со
ссылками и без, журнал регистрации старше политики. Разбор
делит находки на «чинится автоматически» (производные итоги)
и «только решением владельца» (битые ссылки — в карантин,
помеченные со ссылками — не удаляются).

Запуск: src/scripts/.venv/bin/python src/scripts/checks_platform_maintenance.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS platform197_copy CASCADE;
CREATE SCHEMA platform197_copy;
CREATE TABLE platform197_copy.products (id int PRIMARY KEY, name text);
CREATE TABLE platform197_copy.movements (
    id bigint PRIMARY KEY, warehouse int, product_id int, qty numeric);
CREATE TABLE platform197_copy.totals (
    warehouse int, product_id int, qty numeric,
    PRIMARY KEY (warehouse, product_id));
CREATE TABLE platform197_copy.catalog_items (
    id int PRIMARY KEY, name text, marked_for_deletion boolean);
CREATE TABLE platform197_copy.documents (
    id int PRIMARY KEY, item_id int, archived boolean);
CREATE TABLE platform197_copy.registration_log (
    id bigint PRIMARY KEY, at timestamptz, event text);
CREATE TABLE platform197_copy.registration_archive (
    id bigint, at timestamptz, event text);
CREATE TABLE platform197_copy.quarantine (
    id bigint, product_id int, reason text);
CREATE TABLE platform197_copy.deletion_protocol (
    item_id int, decision text, reason text);
INSERT INTO platform197_copy.products SELECT g, 'Товар ' || g FROM generate_series(1, 100) g;
INSERT INTO platform197_copy.movements
SELECT g, 1 + (g % 5), 1 + (g % 100), 1 FROM generate_series(1, 10000) g;
INSERT INTO platform197_copy.movements VALUES
 (10001, 1, 991, 5), (10002, 1, 992, 5), (10003, 2, 993, 5);
INSERT INTO platform197_copy.totals
SELECT warehouse, product_id, sum(qty) FROM platform197_copy.movements
WHERE product_id <= 100 GROUP BY warehouse, product_id;
UPDATE platform197_copy.totals SET qty = qty + 7
WHERE (warehouse, product_id) IN ((1, 1), (2, 2));
INSERT INTO platform197_copy.catalog_items VALUES
 (1, 'Ссылается архив', true), (2, 'Без ссылок', true), (3, 'Ссылается документ', true),
 (4, 'Обычный', false);
INSERT INTO platform197_copy.documents VALUES (1, 1, true), (2, 3, false);
INSERT INTO platform197_copy.registration_log
SELECT g, now() - interval '120 days', 'old' FROM generate_series(1, 5000) g;
INSERT INTO platform197_copy.registration_log
SELECT 5000 + g, now() - interval '10 days', 'fresh' FROM generate_series(1, 1000) g;
""")

    broken = int(psql("""
SELECT count(*) FROM platform197_copy.movements m
LEFT JOIN platform197_copy.products p ON p.id = m.product_id
WHERE p.id IS NULL"""))
    mismatch = int(psql("""
SELECT count(*) FROM platform197_copy.totals t
WHERE t.qty <> (SELECT coalesce(sum(m.qty), 0) FROM platform197_copy.movements m
                WHERE m.warehouse = t.warehouse AND m.product_id = t.product_id)"""))
    assert broken == 3 and mismatch == 2, (broken, mismatch)
    print(f"[ok] ТИИ-диагностика на копии: битых ссылок {broken}, расхождений итогов {mismatch} — отчёт разобран до исправления")

    psql("""
DELETE FROM platform197_copy.totals;
INSERT INTO platform197_copy.totals
SELECT warehouse, product_id, sum(qty) FROM platform197_copy.movements
WHERE product_id IN (SELECT id FROM platform197_copy.products)
GROUP BY warehouse, product_id;
INSERT INTO platform197_copy.quarantine
SELECT m.id, m.product_id, 'битая ссылка: владелец решает, не удаляем молча'
FROM platform197_copy.movements m
LEFT JOIN platform197_copy.products p ON p.id = m.product_id
WHERE p.id IS NULL;
DELETE FROM platform197_copy.movements m
USING platform197_copy.quarantine q WHERE q.id = m.id;
""")
    mismatch_after = int(psql("""
SELECT count(*) FROM platform197_copy.totals t
WHERE t.qty <> (SELECT coalesce(sum(m.qty), 0) FROM platform197_copy.movements m
                WHERE m.warehouse = t.warehouse AND m.product_id = t.product_id)"""))
    quarantined = int(psql("SELECT count(*) FROM platform197_copy.quarantine"))
    assert mismatch_after == 0 and quarantined == 3
    print("[ok] исправление по границе: производные итоги пересчитаны из движений (расхождений 0); битые ссылки не удалены, а ушли в карантин владельцу")

    psql("""
INSERT INTO platform197_copy.registration_archive
SELECT id, at, event FROM platform197_copy.registration_log
WHERE at < now() - interval '90 days';
DELETE FROM platform197_copy.registration_log
WHERE at < now() - interval '90 days';
""")
    online = int(psql("SELECT count(*) FROM platform197_copy.registration_log"))
    archived = int(psql("SELECT count(*) FROM platform197_copy.registration_archive"))
    assert (online, archived) == (1000, 5000), (online, archived)
    print(f"[ok] журнал регистрации: онлайн по политике 90 дней осталось {online}, в архив ушло {archived}")

    psql("""
INSERT INTO platform197_copy.deletion_protocol
SELECT c.id,
       CASE WHEN EXISTS (SELECT 1 FROM platform197_copy.documents d WHERE d.item_id = c.id)
            THEN 'keep' ELSE 'delete' END,
       CASE WHEN EXISTS (SELECT 1 FROM platform197_copy.documents d
                         WHERE d.item_id = c.id AND d.archived)
            THEN 'ссылка архивного документа' 
            WHEN EXISTS (SELECT 1 FROM platform197_copy.documents d WHERE d.item_id = c.id)
            THEN 'ссылка активного документа' ELSE 'ссылок нет' END
FROM platform197_copy.catalog_items c WHERE c.marked_for_deletion;
DELETE FROM platform197_copy.catalog_items c
WHERE c.marked_for_deletion
  AND NOT EXISTS (SELECT 1 FROM platform197_copy.documents d WHERE d.item_id = c.id);
""")
    remaining = psql("""
SELECT string_agg(id::text, ',' ORDER BY id) FROM platform197_copy.catalog_items""")
    protocol = psql("""
SELECT string_agg(item_id || ':' || decision, ',' ORDER BY item_id)
FROM platform197_copy.deletion_protocol""")
    assert remaining == "1,3,4", remaining
    assert protocol == "1:keep,2:delete,3:keep", protocol
    print(f"[ok] помеченные объекты: удалён только №2 без ссылок; №1 (архив) и №3 (документ) сохранены, протокол: {protocol}")


if __name__ == "__main__":
    main()
