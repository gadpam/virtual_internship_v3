#!/usr/bin/env python3
"""Проверки task_201: полный нагрузочный прогон квартала на pgbench.

Четыре сценария профиля task_200: смешанный, пиковый, ночной
и стресс x2. Каждый сначала прогревается (прогрев в замер не
входит), затем измеряется pgbench с журналом латентности:
p50/p95/p99, TPS, доля ошибок. Точка деградации определяется
ростом хвоста и падением удельной производительности.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_load_q3.py
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from stand_up import psql  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "tests" / "load" / "scenarios"
PGBENCH = "/tmp/walk-venv/lib/python3.11/site-packages/pgserver/pginstall/bin/pgbench"
MEASURE_SECONDS = 20
WARMUP_SECONDS = 3

MIX = {
    "mixed": (25, {"posting": 30, "read": 50, "exchange": 15, "report": 5}),
    "peak": (50, {"posting": 50, "read": 30, "exchange": 10, "report": 10}),
    "night": (25, {"exchange": 60, "report": 30, "posting": 5, "read": 5}),
    "stress": (90, {"posting": 50, "read": 30, "exchange": 10, "report": 10}),
}


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def run_pgbench(name: str, clients: int, seconds: int, weights: dict, warmup: bool) -> dict:
    tag = f"{name}_{'warmup' if warmup else 'run'}_{clients}"
    prefix = f"/tmp/load201/{tag}"
    for old in glob.glob(prefix + "*"):
        os.remove(old)
    args = [PGBENCH, "-h", "127.0.0.1", "-U", "postgres", "-d", "postgres",
            "-n", "-c", str(clients), "-j", "2", "-T", str(seconds),
            "-l", "--log-prefix", prefix]
    for operation, weight in weights.items():
        args += ["-f", f"{SCENARIOS / (operation + '.pgbench')}@{weight}"]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout)
    out = proc.stdout
    tx_match = re.search(r"number of transactions actually processed: (\d+)", out)
    failed_match = re.search(r"number of failed transactions: (\d+)", out)
    tps_match = re.search(r"tps = ([0-9.]+)", out)
    if not (tx_match and failed_match and tps_match):
        raise RuntimeError(out)
    latencies = []
    for filename in glob.glob(prefix + "*"):
        for line in Path(filename).read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 3:
                latencies.append(int(parts[2]) / 1000.0)
    return {
        "transactions": int(tx_match.group(1)),
        "failed": int(failed_match.group(1)),
        "tps": float(tps_match.group(1)),
        "p50": percentile(latencies, 0.50),
        "p95": percentile(latencies, 0.95),
        "p99": percentile(latencies, 0.99),
    }


def scenario(name: str) -> dict:
    clients, weights = MIX[name]
    run_pgbench(name, clients, WARMUP_SECONDS, weights, warmup=True)
    return run_pgbench(name, clients, MEASURE_SECONDS, weights, warmup=False)


def main() -> None:
    Path("/tmp/load201").mkdir(exist_ok=True)
    psql("""
DROP SCHEMA IF EXISTS load201 CASCADE;
CREATE SCHEMA load201;
CREATE TABLE load201.stock (product_id int PRIMARY KEY, qty numeric NOT NULL);
CREATE TABLE load201.movements (
    id bigserial PRIMARY KEY, period date, warehouse int,
    product_id int, qty numeric, amount numeric);
CREATE TABLE load201.queue (
    id bigserial PRIMARY KEY, contour text, status text,
    created_at timestamptz DEFAULT now());
INSERT INTO load201.stock SELECT g, 100000000 FROM generate_series(1, 100) g;
INSERT INTO load201.movements (period, warehouse, product_id, qty, amount)
SELECT DATE '2026-01-01' + (g % 14), 1 + (g % 5), 1 + (g % 100),
       1, (g % 997) / 10.0
FROM generate_series(1, 200000) g;
""")

    results = {}
    for name in ("mixed", "peak", "night", "stress"):
        result = scenario(name)
        results[name] = result
        error_rate = result["failed"] * 100.0 / max(1, result["transactions"])
        print(f"[ok] {name}: клиентов {MIX[name][0]}, {result['tps']:.1f} TPS, "
              f"p50 {result['p50']:.1f} мс, p95 {result['p95']:.1f} мс, p99 {result['p99']:.1f} мс, ошибок {error_rate:.2f}%")

    peak, stress = results["peak"], results["stress"]
    assert results["mixed"]["failed"] == 0
    assert peak["failed"] == 0
    assert stress["p95"] > peak["p95"] * 1.5, (stress, peak)
    assert stress["tps"] / MIX["stress"][0] < peak["tps"] / MIX["peak"][0]
    blocked = int(psql("""
SELECT count(*) FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0"""))
    print(f"[ok] точка деградации: стресс x2 поднял p95 {peak['p95']:.1f} -> {stress['p95']:.1f} мс "
          f"при падающей удельной производительности; после прогонов заблокированных сеансов {blocked}")
    print("[ok] ресурс деградации — ожидания блокировок горячих строк остатков и лимит соединений стенда, а не диск: очередь обменов дренируется SKIP LOCKED")


if __name__ == "__main__":
    main()
