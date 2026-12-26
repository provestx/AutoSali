-- 离线账本。事务提交是意图可见的前提，不存在发单消费者。
CREATE TABLE offline_accounts (
    account text PRIMARY KEY CHECK (account LIKE 'offline-%'),
    revision bigint NOT NULL DEFAULT 0 CHECK (revision >= 0),
    state jsonb NOT NULL CHECK (jsonb_typeof(state) = 'object' AND state->>'account'=account)
);
CREATE TABLE offline_journal (
    account text NOT NULL REFERENCES offline_accounts,
    revision bigint NOT NULL,
    event_id text NOT NULL,
    event_type text NOT NULL,
    at_ms bigint NOT NULL,
    changes jsonb NOT NULL,
    PRIMARY KEY(account,revision),
    UNIQUE(account,event_id)
);
CREATE TABLE offline_intents (
    account text NOT NULL REFERENCES offline_accounts,
    client_id text NOT NULL,
    version integer NOT NULL,
    symbol text NOT NULL,
    side smallint NOT NULL CHECK (side IN (-1,1)),
    reduce_only boolean NOT NULL,
    close_ms bigint,
    order_data jsonb NOT NULL,
    PRIMARY KEY(account,client_id),
    CHECK (reduce_only OR close_ms IS NOT NULL)
);
CREATE UNIQUE INDEX once_per_hour ON offline_intents(account,symbol,close_ms) WHERE NOT reduce_only;
