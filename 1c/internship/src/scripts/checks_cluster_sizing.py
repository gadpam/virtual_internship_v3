#!/usr/bin/env python3
"""Проверки task_199: расчёт кластера от пиковых сеансов.

Плановые допущения стенда (не «истина платформы», а параметры
расчёта): до 25 сеансов на рабочий процесс, память процесса
512 МБ + 64 МБ на сеанс, пул 10 соединений с СУБД на процесс
(вариант 8 — после оптимизации). Расчёт отвечает, какой ресурс
кончится первым на стенде, в целевом проде и при росте x2.

Запуск: src/scripts/.venv/bin/python src/scripts/checks_cluster_sizing.py
"""

from __future__ import annotations

import math

SESSIONS_PER_PROCESS = 25
PROCESS_BASE_MB = 512
SESSION_MB = 64
STAND_RAM_MB = 3900
STAND_DB_CONNECTIONS = 100
TARGET_WORKER_RAM_MB = 32 * 1024


def size(sessions: int, pool_per_process: int) -> dict:
    processes = math.ceil(sessions / SESSIONS_PER_PROCESS)
    memory_per_process = PROCESS_BASE_MB + SESSIONS_PER_PROCESS * SESSION_MB
    return {
        "sessions": sessions,
        "processes": processes,
        "memory_per_process_mb": memory_per_process,
        "cluster_memory_mb": processes * memory_per_process,
        "db_connections": processes * pool_per_process,
    }


def main() -> None:
    stand = size(50, 10)
    assert stand["processes"] == 2
    assert stand["cluster_memory_mb"] > STAND_RAM_MB
    print(f"[ok] стенд 50 сеансов: процессов {stand['processes']}, память кластера "
          f"{stand['cluster_memory_mb']} МБ при {STAND_RAM_MB} МБ хоста — первым кончится память, не СУБД")

    target = size(300, 10)
    assert target["processes"] == 12
    assert target["db_connections"] > STAND_DB_CONNECTIONS
    per_server_mb = target["cluster_memory_mb"] / 2
    assert per_server_mb < TARGET_WORKER_RAM_MB
    print(f"[ok] цель 300 сеансов: процессов {target['processes']} (2 сервера x 6), "
          f"память {per_server_mb:.0f} МБ на сервер влезает, а соединения {target['db_connections']} > лимита СУБД 100 — первое узкое место названо")

    optimized_pool = size(300, 8)
    assert optimized_pool["db_connections"] <= STAND_DB_CONNECTIONS
    print(f"[ok] лечение без железа: пул 10 -> 8 на процесс даёт {optimized_pool['db_connections']} соединений и возвращает запас административным подключениям")

    doubled = size(600, 8)
    assert doubled["processes"] == 24 and doubled["db_connections"] == 192
    print(f"[ok] рост x2: процессов {doubled['processes']}, соединений {doubled['db_connections']} — "
          f"понадобятся 4 рабочих сервера и лимит СУБД от 220, равномерного роста ресурсов не бывает")


if __name__ == "__main__":
    main()
