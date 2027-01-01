"""隔离发行验收。只读正式源，不访问账户或用户场次。"""

import asyncio, sys, tempfile, subprocess
from pathlib import Path
from types import SimpleNamespace as NS
from autosali.abi import flow_install as fi
from autosali.strategies import modules as m
from autosali.control import demo_modules as panel
from autosali.abi.forecast_group import REVIEW
from autosali.okx.wire import now_ms
from autosali.updates.payload import sha
import os

S = "38d19084f868fe042e151bf8bc2376e5873a5b97"
M = "bde6145d9b0f167b5c2fc5132f49e127405021ae"
A = "cba1b498263e0bca8dda0faba2e71977b773d367ff8c01db38c934237c658285"
K = "d119b9274edba24e5c8869d315c134eaac504a2d89cd739afd5630d17ed16654"
assert __debug__
with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    ops = base / "data" / "Operators" / fi.directory().name
    fi.directory = lambda: ops
    print(fi.install(expected_commit=M, expected_manifest=A), flush=True)
    a = fi.installed(version="0.2.2", manifest=A)
    assert (a.entries[3]["id"], a.entries[3]["version"]) == ("pair-net", "0.1.0")
    s, g, heads = m.discover()
    assert heads == (S, M)
    assert sha(m.encode(s)) == "754c14923ecccaa86b49efbd6f72eb54635a3e0d3de0f971efa72a51d5a16724"
    assert sha(m.encode(g)) == "ff8edd789c7d67f2ec6c42e5f4f3d8aab40547182b2c4b4c0fd3b849258e46a1"
    print("已验签", heads, flush=True)
    # 之后只回放上面已签发的同一快照，隔离窗口，不接入后台服务。
    m.discover = lambda: (s, g, heads)
    fi.installed = lambda **kw: a
    lib = m.Library()
    t = REVIEW.next(now_ms())
    option = lib.check(a, t)[0][K]
    assert option.rule.version == "0.1.1" and option.rule.maxPositions == 5
    control = NS(
        managed=True,
        window=True,
        stopping=False,
        account=None,
        demo=NS(revision=1, can_restart=lambda: True),
        lease=NS(heartbeat=lambda: None),
        window_request=lambda *args: None,
    )

    def call(action="list", **kw):
        req = dict(op="demoModules", version="0.2.2", manifest=A, action=action, **kw)
        return asyncio.run(panel.dispatch(control, req, "isolated", None))["modules"]

    state = call()
    row = next(x for x in state["options"] if x["choice"]["module"] == K)
    assert not state["active"] and row["cash"] and row["choice"] == option.frozen(m.DEFAULT)
    for i, key in enumerate([K, "", K, ""]):
        state = call("install" if i == 0 else "rollback", generation=i, key=key, confirmed=True)
        assert state["active"] == key and m.Library().snapshot()[1] == (key or None)
        if key:
            for budget in (m.DEFAULT, m.CASH):
                assert m.Library().load(a, t, option.frozen(budget)) == option
        print("选择/回退", i + 1, key or "pair-net 0.1.0", flush=True)
    (base / "release").symlink_to(base / "data" / "PairModels" / A)
    import shutil

    shutil.copytree(ops, base / "operators")
    pin = "4527774b777aa6123a1e71ac8637089bfdff77f23ebdaff4c7b6ba3ec0dc0cc5"
    raw = m.source._get(m.source._component_url(S, pin), 524288)
    assert sha(raw) == pin
    (base / "strategy.json").write_bytes(raw)
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_flow_modules.py"],
        env=dict(os.environ, FLOW_REPLAY_INPUTS=tmp),
        check=True,
    )
