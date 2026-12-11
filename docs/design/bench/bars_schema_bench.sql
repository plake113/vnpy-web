-- 对照实验：现有 bars 结构 vs 建议结构
-- 用法：在一个一次性 PostgreSQL 实例上执行（会 DROP / 建表 / 灌 2400 万行）
--   initdb -D <data> -U bench --auth=trust
--   pg_ctl -D <data> -o "-p 55432 -c shared_buffers=2GB -c max_wal_size=8GB \
--          -c maintenance_work_mem=1GB -c fsync=off -c synchronous_commit=off" start
--   psql -h 127.0.0.1 -p 55432 -U bench -d postgres -f bars_schema_bench.sql
-- 2026-12-10 实测（PG 17.10 / Windows x64 / 24,000,000 行）：
--   A 装载 134.4 s，总 5355 MB（堆 3409 / 索引 1945）
--   B 装载  72.0 s，总 3096 MB（堆 2131 / 索引  964）
--   单标的一年 24.7 ms → 13.5 ms；单日横截面 754 ms → 115 ms；全表聚合 807 ms → 1120 ms

\set ON_ERROR_STOP on
\timing on

-- ============ A：仓库现有 bars 表结构（文本键 + 单一唯一约束 + serial 主键） ============
DROP TABLE IF EXISTS bars_a CASCADE;
CREATE TABLE bars_a (
    id            serial PRIMARY KEY,
    gateway_name  varchar(64)  NOT NULL,
    instrument_key varchar(128) NOT NULL,
    symbol        varchar(64)  NOT NULL,
    exchange      varchar(16)  NOT NULL,
    interval      varchar(16)  NOT NULL,
    "datetime"    timestamptz  NOT NULL,
    volume        float8 NOT NULL,
    turnover      float8 NOT NULL,
    open_interest float8 NOT NULL,
    open_price    float8 NOT NULL,
    high_price    float8 NOT NULL,
    low_price     float8 NOT NULL,
    close_price   float8 NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_bars_a UNIQUE (instrument_key, interval, "datetime")
) WITH (autovacuum_enabled = false);

\echo '=== A: load 24M rows ==='
INSERT INTO bars_a (gateway_name, instrument_key, symbol, exchange, interval, "datetime",
                    volume, turnover, open_interest, open_price, high_price, low_price, close_price)
SELECT 'tdx',
       'sh' || lpad(i::text, 6, '0') || '.SSE',
       lpad(i::text, 6, '0'),
       'SSE',
       '1m',
       (('2000-01-03'::date + d) + make_interval(mins => CASE WHEN m < 120 THEN 570 + m ELSE 780 + (m - 120) END))
           AT TIME ZONE 'Asia/Shanghai',
       100000 + (m * 37) % 900000,
       1000000.0 + (m * 1234) % 5000000,
       0,
       10.00 + (m % 100) * 0.01,
       10.50 + (m % 100) * 0.01,
       9.50  + (m % 100) * 0.01,
       10.20 + (m % 100) * 0.01
FROM generate_series(1, 400) AS i,
     generate_series(0, 249) AS d,
     generate_series(0, 239) AS m;

-- ============ B：建议结构（int4 标的键 + 月度分区 + 复合主键 + 无代理键/审计列） ============
DROP TABLE IF EXISTS bars_b CASCADE;
CREATE TABLE bars_b (
    instrument_id int4        NOT NULL,
    ts            timestamptz NOT NULL,
    open          float8 NOT NULL,
    high          float8 NOT NULL,
    low           float8 NOT NULL,
    close         float8 NOT NULL,
    volume        int8   NOT NULL,
    amount        int8   NOT NULL,
    PRIMARY KEY (instrument_id, ts)
) PARTITION BY RANGE (ts);

DO $$
DECLARE start_month date := '2000-01-01';
BEGIN
    FOR k IN 0..13 LOOP
        EXECUTE format(
            'CREATE TABLE bars_b_%s PARTITION OF bars_b FOR VALUES FROM (%L) TO (%L)',
            to_char(start_month + (k || ' month')::interval, 'YYYYMM'),
            start_month + (k || ' month')::interval,
            start_month + ((k + 1) || ' month')::interval);
    END LOOP;
END $$;

\echo '=== B: load 24M rows ==='
INSERT INTO bars_b (instrument_id, ts, open, high, low, close, volume, amount)
SELECT i,
       (('2000-01-03'::date + d) + make_interval(mins => CASE WHEN m < 120 THEN 570 + m ELSE 780 + (m - 120) END))
           AT TIME ZONE 'Asia/Shanghai',
       10.00 + (m % 100) * 0.01,
       10.50 + (m % 100) * 0.01,
       9.50  + (m % 100) * 0.01,
       10.20 + (m % 100) * 0.01,
       100000 + (m * 37) % 900000,
       100000000 + (m * 1234) % 500000000
FROM generate_series(1, 400) AS i,
     generate_series(0, 249) AS d,
     generate_series(0, 239) AS m;

VACUUM (ANALYZE) bars_a;
VACUUM (ANALYZE) bars_b;

\echo '=== sizes（分区表要累加子表，父表 pg_total_relation_size 返回 0） ==='
SELECT 'bars_a' AS obj,
       pg_size_pretty(pg_total_relation_size('bars_a')) AS total,
       pg_size_pretty(pg_relation_size('bars_a'))       AS heap,
       pg_size_pretty(pg_indexes_size('bars_a'))        AS idx
UNION ALL
SELECT 'bars_b',
       pg_size_pretty(sum(pg_total_relation_size(c.oid))),
       pg_size_pretty(sum(pg_relation_size(c.oid))),
       pg_size_pretty(sum(pg_indexes_size(c.oid)))
FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
WHERE i.inhparent = 'bars_b'::regclass;

\echo '=== Q1 单标的一年 ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)
SELECT "datetime", open_price, high_price, low_price, close_price
FROM bars_a
WHERE instrument_key = 'sh000001.SSE' AND interval = '1m'
  AND "datetime" >= '2000-01-01' AND "datetime" < '2001-01-01'
ORDER BY "datetime";

EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)
SELECT ts, open, high, low, close
FROM bars_b
WHERE instrument_id = 1 AND ts >= '2000-01-01' AND ts < '2001-01-01'
ORDER BY ts;

\echo '=== Q2 某一天全市场横截面 ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)
SELECT count(*), sum(volume) FROM bars_a
WHERE "datetime" >= '2000-06-01' AND "datetime" < '2000-06-02';

EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)
SELECT count(*), sum(volume) FROM bars_b
WHERE ts >= '2000-06-01' AND ts < '2000-06-02';

\echo '=== Q3 全表聚合 ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)
SELECT count(*), sum(turnover) FROM bars_a;

EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF)
SELECT count(*), sum(amount) FROM bars_b;

-- ============ 21 亿复现 ============
\echo '=== int4 序列与算术溢出 ==='
CREATE TEMP TABLE t_serial (id serial PRIMARY KEY, v int);
SELECT setval('t_serial_id_seq', 2147483647);
INSERT INTO t_serial (v) VALUES (1);       -- 期望：nextval: reached maximum value of sequence ...
SELECT 2147483647::int4 + 1;               -- 期望：integer out of range
