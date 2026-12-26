-- 仅保存模拟环境和离线研究数据。行情按品种哈希分区，分区内按时间范围检索。
CREATE TABLE bars (
    symbol text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('trade','mark')),
    interval_ms integer NOT NULL CHECK (interval_ms IN (300000,3600000)),
    start_ms bigint NOT NULL CHECK (start_ms>0 AND start_ms%interval_ms=0),
    o numeric NOT NULL CHECK(o>0),
    h numeric NOT NULL CHECK(h>=GREATEST(o,c)),
    l numeric NOT NULL CHECK(l>0 AND l<=LEAST(o,c)),
    c numeric NOT NULL CHECK(c>0),
    quote_volume numeric NOT NULL CHECK(quote_volume>=0),
    confirmed boolean NOT NULL CHECK(confirmed),
    received_ms bigint NOT NULL CHECK(received_ms >= start_ms + interval_ms),
    PRIMARY KEY (symbol,kind,interval_ms,start_ms)
) PARTITION BY HASH(symbol);

DO $partitions$
BEGIN
    FOR i IN 0..7 LOOP
        EXECUTE format('CREATE TABLE bars_%s PARTITION OF bars FOR VALUES WITH (MODULUS 8, REMAINDER %s)', i,i);
    END LOOP;
END
$partitions$;

CREATE TABLE funding_rates (
    symbol text NOT NULL, at_ms bigint NOT NULL, rate numeric NOT NULL,
    PRIMARY KEY(symbol, at_ms)
);

CREATE TABLE market_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at_ms bigint NOT NULL,
    symbol text NOT NULL,
    kind text NOT NULL,
    interval_ms integer NOT NULL,
    start_ms bigint NOT NULL,
    end_ms bigint NOT NULL,
    missing jsonb NOT NULL,
    outcome text NOT NULL,
    inserted integer NOT NULL
);
CREATE INDEX ON market_audit(symbol, kind, interval_ms, at_ms);

CREATE TABLE snapshots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at_ms bigint NOT NULL,
    category text NOT NULL,
    payload jsonb NOT NULL
);
CREATE INDEX ON snapshots(category,at_ms);

CREATE TABLE feed_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at_ms bigint NOT NULL,
    stream text NOT NULL,
    status text NOT NULL,
    detail text NOT NULL
);
