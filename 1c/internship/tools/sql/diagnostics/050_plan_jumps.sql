-- =============================================================================
-- 050: диагностика «план прыгает» (task_189, PostgreSQL-контур).
-- Симптом: один запрос быстр для филиала и медленен для распределительного
-- центра. Сравниваются планы двух параметров и актуальность статистики.
-- =============================================================================

-- 1. Перекос распределения: самые частые значения и их частоты.
SELECT schemaname, tablename, attname, most_common_vals, most_common_freqs
FROM pg_stats
WHERE schemaname = 'perf189' AND tablename = 'sniff_events';

-- 2. Два фактических плана одного запроса: малый и большой параметр.
EXPLAIN (ANALYZE, BUFFERS)
SELECT product_id, sum(amount)
FROM perf189.sniff_events WHERE warehouse = 2 GROUP BY product_id;

EXPLAIN (ANALYZE, BUFFERS)
SELECT product_id, sum(amount)
FROM perf189.sniff_events WHERE warehouse = 1 GROUP BY product_id;

-- 3. Generic plan подготовленного запроса: аналог плана, построенного
-- под первое/усреднённое значение параметра (MS SQL parameter sniffing).
SET plan_cache_mode = 'force_generic_plan';
PREPARE diag_report(int) AS
SELECT product_id, sum(amount)
FROM perf189.sniff_events WHERE warehouse = $1 GROUP BY product_id;
EXPLAIN EXECUTE diag_report(2);
DEALLOCATE diag_report;

-- 4. Лечение проверяется планами, а не надеждой: custom plan на параметр.
SET plan_cache_mode = 'force_custom_plan';
PREPARE diag_report(int) AS
SELECT product_id, sum(amount)
FROM perf189.sniff_events WHERE warehouse = $1 GROUP BY product_id;
EXPLAIN EXECUTE diag_report(2);
EXPLAIN EXECUTE diag_report(1);
DEALLOCATE diag_report;

-- 5. Статистика после массовой загрузки обновляется осознанно, в окно,
-- с последующей сверкой ключевых запросов (см. план в чек-листе).
-- ANALYZE perf189.stats_events;
