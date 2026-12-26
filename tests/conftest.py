import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from autookx.store import database


@pytest.fixture
def pg_db():
    dsn = os.getenv("AUTOOKX_TEST_DSN")
    if not dsn:
        pytest.skip("需要显式指定 AUTOOKX_TEST_DSN")
    schema = f"autookx_test_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.info.dbname.endswith("_test"), "仅允许独立的 *_test 测试库"
        try:
            with database(dsn, schema=schema) as db:
                yield db, dsn, schema
        finally:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
