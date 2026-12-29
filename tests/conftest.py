import subprocess
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from autosali.settings import setting
from autosali.store import database
from autosali.updates import delivery


@pytest.fixture
def github_record(monkeypatch):
    """用真实本机 Git 提交和树模拟 GitHub API 的已签名结果，联网联调另行执行。"""

    def attach(root):
        def record(channel, reads=None):
            def resolve(ref):
                return subprocess.check_output(
                    ["git", "rev-parse", ref], cwd=root, text=True
                ).strip()

            return {
                "sha": resolve("HEAD"),
                "author": {"id": 306046961},
                "committer": {"id": 19864447},
                "commit": {
                    "tree": {"sha": resolve("HEAD^{tree}")},
                    "verification": {"verified": True, "reason": "valid"},
                },
            }

        monkeypatch.setattr(delivery, "github_main", record)

    return attach


@pytest.fixture
def pg_db():
    dsn = setting("AUTOSALI_TEST_DSN")
    if not dsn:
        pytest.skip("需要显式指定 AUTOSALI_TEST_DSN")
    schema = f"autosali_test_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.info.dbname.endswith("_test"), "仅允许独立的 *_test 测试库"
        try:
            with database(dsn, schema=schema) as db:
                yield db, dsn, schema
        finally:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def historical_strategy_client(monkeypatch):
    """重放 0.5 客户端的签名目录、安装和冻结流程，不修改旧包的兼容边界。"""
    from autosali.strategies import contract, library, portfolio

    for module in (contract, library, portfolio):
        monkeypatch.setattr(module, "APP", "0.5.35")
