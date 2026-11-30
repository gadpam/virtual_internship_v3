#!/usr/bin/env python3
"""Проверки task_193: резервное копирование и учебное восстановление.

Настоящий pg_dump схемы стенда в отдельный каталог хранения,
контроль SHA-256 и размера, восстановление pg_restore в новую
базу и сверка контрольной суммы строк до и после. Политика
FULL/DIFF/LOG с RPO 15 минут хранится таблицей, а не текстом.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_backup_restore.py
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

BIN = Path("/tmp/walk-venv/lib/python3.11/site-packages/pgserver/pginstall/bin")
BACKUP_DIR = Path("/tmp/rih-backups-task193")
TARGET_DB = "rih_restore_193"
CHECKSUM_SQL = """
SELECT count(*) || '|' || round(sum(amount), 2) || '|' ||
       md5(string_agg(id::text || ':' || amount::text, ',' ORDER BY id))
FROM backup193_source.movements
"""


def run(args: list[str]) -> str:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout.strip()


def psql_db(database: str, sql: str) -> str:
    return run([str(BIN / "psql"), "-X", "-q", "-t", "-A", "-h", "127.0.0.1",
                "-U", "postgres", "-d", database, "-c", sql])


def main() -> None:
    psql("""
DROP SCHEMA IF EXISTS backup193_source CASCADE;
DROP SCHEMA IF EXISTS backup193_catalog CASCADE;
CREATE SCHEMA backup193_source;
CREATE SCHEMA backup193_catalog;
CREATE TABLE backup193_source.movements (
    id bigint PRIMARY KEY, account text NOT NULL, amount numeric NOT NULL);
INSERT INTO backup193_source.movements
SELECT g, 'ACC-' || (g % 100), (g % 997) / 10.0
FROM generate_series(1, 100000) g;
CREATE TABLE backup193_catalog.policy (
    backup_type text PRIMARY KEY, schedule text NOT NULL,
    retention_days int NOT NULL, target_rpo_minutes int NOT NULL);
INSERT INTO backup193_catalog.policy VALUES
 ('FULL', 'daily 23:00', 30, 1440),
 ('DIFF', 'every 6 hours', 30, 360),
 ('LOG', 'every 15 minutes', 3, 15);
CREATE TABLE backup193_catalog.backup_log (
    at timestamptz DEFAULT now(), backup_type text, file_name text,
    size_bytes bigint, sha256 text, status text, storage text);
""")
    policy = psql("""
SELECT backup_type || ':' || target_rpo_minutes
FROM backup193_catalog.policy ORDER BY backup_type""")
    assert "LOG:15" in policy.splitlines(), policy

    before = psql(CHECKSUM_SQL)
    shutil.rmtree(BACKUP_DIR, ignore_errors=True)
    BACKUP_DIR.mkdir(parents=True)
    backup_file = BACKUP_DIR / "rih_FULL_task193.dump"
    run([str(BIN / "pg_dump"), "-h", "127.0.0.1", "-U", "postgres",
         "-d", "postgres", "-n", "backup193_source", "-Fc", "-Z", "6",
         "-f", str(backup_file)])
    payload = backup_file.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    free_bytes = shutil.disk_usage(BACKUP_DIR).free
    assert payload and free_bytes > len(payload) * 10

    psql(f"DROP DATABASE IF EXISTS {TARGET_DB}")
    psql(f"CREATE DATABASE {TARGET_DB}")
    restore_started = time.perf_counter()
    run([str(BIN / "pg_restore"), "-h", "127.0.0.1", "-U", "postgres",
         "-d", TARGET_DB, "-1", str(backup_file)])
    after = psql_db(TARGET_DB, CHECKSUM_SQL)
    restore_seconds = time.perf_counter() - restore_started
    psql(f"DROP DATABASE {TARGET_DB}")
    assert after == before, (before, after)
    assert restore_seconds < 3600, restore_seconds

    psql(f"""
INSERT INTO backup193_catalog.backup_log
    (backup_type, file_name, size_bytes, sha256, status, storage)
VALUES ('FULL', '{backup_file.name}', {len(payload)}, '{digest}', 'ok',
        '/tmp/rih-backups-task193 (отдельный каталог хранения стенда)');
""")
    logged = psql("SELECT status || '|' || size_bytes FROM backup193_catalog.backup_log")
    assert logged == f"ok|{len(payload)}", logged

    print(f"[ok] политика: FULL ежедневно, DIFF каждые 6 ч, LOG каждые 15 мин -> RPO 15 минут; окно хранения полных копий 30 дней")
    print(f"[ok] копия: {backup_file.name}, {len(payload)} байт, SHA-256 {digest[:16]}…, свободного места {free_bytes} байт")
    print(f"[ok] восстановление в новую базу за {restore_seconds:.2f} с: контрольная сумма до/после совпала ({before.split('|')[0]} строк)")
    print("[ok] журнал копий записан; непроверенная копия в отчёте называется запланированной, эта — проверенная")


if __name__ == "__main__":
    main()
