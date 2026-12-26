CREATE TABLE leases (
    scope text PRIMARY KEY,
    epoch bigint NOT NULL CHECK(epoch>0),
    owner text NOT NULL,
    last_ms bigint NOT NULL,
    released boolean NOT NULL
);
CREATE TABLE alerts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at_ms bigint NOT NULL,
    scope text NOT NULL,
    event text NOT NULL,
    state text NOT NULL CHECK (state IN ('open','resolved')),
    mailed_ms bigint
);
CREATE UNIQUE INDEX alerts_open ON alerts(scope,event) WHERE state='open';

CREATE TABLE research_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    parent bigint REFERENCES research_versions(id),
    created_ms bigint NOT NULL,
    kind text NOT NULL CHECK (kind IN ('draft','publish','rollback')),
    params jsonb NOT NULL CHECK(jsonb_typeof(params)='object')
);
CREATE TABLE control_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at_ms bigint NOT NULL, action text NOT NULL, outcome text NOT NULL
);
CREATE TABLE research_jobs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_ms bigint NOT NULL, ended_ms bigint,
    params jsonb NOT NULL,
    state text NOT NULL CHECK(state IN ('running','complete','failed','interrupted')),
    result jsonb
);
CREATE UNIQUE INDEX research_only_one ON research_jobs(state) WHERE state='running';
