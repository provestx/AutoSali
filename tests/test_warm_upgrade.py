"""只用临时目录、合成分钟线与数值夹具，不生成真实行情回执。"""

from types import SimpleNamespace as NS
from unittest.mock import patch

from test_flow_modules import public_sample
from test_local_risk import PIN, T

from autosali.abi.flow_history import replay
from autosali.flow_checkpoint import Cache
from autosali.flow_history_feed import Historical, History
from autosali.flow_market_feed import STEP, Book
from autosali.flow_market_tape import Tape
from autosali.updates.payload import sha


def cycle(root, t, delay=0, *, old=False, pin=PIN):
    names = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP", "XRP-USDT-SWAP")
    tape = Tape(root / "pair-monitor", pin)
    pair = NS(kernel=NS(p=NS(BTC=names[0])), materials=NS(digest=pin, first_replay_ms=0))
    feed = public_sample(t)
    feed.at += delay
    feed.history_catalog = (t, (sha(str(feed.at).encode()), feed.at, feed.at, 0), {})
    book = Book(feed)
    book.prepare(t, {k: {"instId": k, "listTime": "1500000000000"} for k in names})
    cache = Cache(tape.root.parent)
    history = History(book, cache)
    history.collect(t, deadline=t + STEP)
    calls = []

    def compute(slot, *args):
        calls.append(slot.window.target_ms)
        return [
            {
                "inst_id": k,
                "minute": slot.window.target_ms // 60000,
                **{
                    key + h: v
                    for h in ("15", "30", "60", "120")
                    for key, v in (("prob", 0.5), ("lo", -10), ("q50_", 0), ("hi", 10))
                },
            }
            for k in slot.window.rank_ids
        ]

    with (
        patch.object(Historical, "compute", compute),
        patch("autosali.abi.demo_flow.operators", return_value={}),
    ):
        for stamp in history.stamps:
            slot = history.slot(stamp)

            def evaluate(stamp=stamp, slot=slot):
                if old:
                    return replay(pair, stamp, slot, feed.sync)
                return replay(pair, stamp, slot, feed.sync, cache=cache)

            cache.baseline(pair, stamp, slot, evaluate).verify(stamp, pair.materials)
    assert len(history.stamps) == 96
    if old:
        tape.record(t - STEP, PIN, {}, {})
        tape.advance(t - STEP, b"isolated valuation")
    if pin == PIN and not old and t == T:
        assert tape.prior(t, pair) == (b"isolated valuation", sha(b"isolated valuation"))
    return feed.count, feed.fee_calls, len(calls)


def test_cross_session_recovery_and_revalidation(tmp_path):
    assert cycle(tmp_path, T, old=True) == (17644, 4, 96)
    assert cycle(tmp_path, T) == (0, 0, 0)
    # 旧版只保存完整证据。新目录时间变化后首次建立数值缓存。
    assert cycle(tmp_path, T, 1000) == (0, 0, 96)
    assert cycle(tmp_path, T, 2000) == (0, 0, 0)
    assert cycle(tmp_path, T + STEP) == (60, 4, 1)
    assert cycle(tmp_path, T + STEP, pin="b" * 64) == (0, 0, 96)
    assert Tape(tmp_path / "pair-monitor", "b" * 64).prior(T, None) is None
