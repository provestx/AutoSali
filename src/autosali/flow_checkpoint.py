"""私有公开行情缓存。只存纯数据，不持有授权、账户或实收回执。"""

import os
import stat
from decimal import localcontext
from tempfile import NamedTemporaryFile

import msgspec

from .abi.flow_history import Baseline
from .abi.market_batch import FeeRead
from .abi.public_funding import Funding
from .abi.public_minutes import _EXACT, MINUTE, PublicMinute, _grid
from .flow_market_feed import PLAN, STEP
from .flow_market_tape import folder
from .updates.payload import require, sha


class AssetData(msgspec.Struct):
    bars: dict[int, PublicMinute]
    fees: dict[int, tuple[Funding, int]]
    prior: tuple[int, ...]
    anchor: tuple[int, int] | None
    until: int
    conflict: int
    rechecked: dict[int, tuple[int, int]] = msgspec.field(default_factory=dict)


class Cache:
    def __init__(self, root):
        self.root = folder(root / "history-v1" / str(STEP) / PLAN.digest)

    def _path(self, key):
        return self.root / sha(msgspec.json.encode(key))

    def read(self, key, kind):
        path = self._path(key)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                info = os.fstat(f.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                    or info.st_mode & 0o077
                    or not 64 < info.st_size <= 8 * 1024**2
                ):
                    return None
                data = f.read(info.st_size)
                if len(data) != info.st_size:
                    return None
            if data[:64] != sha(path.name.encode() + data[64:]).encode():
                return None
            return msgspec.msgpack.decode(data[64:], type=kind)
        except (OSError, ValueError, TypeError, msgspec.DecodeError):
            return None

    def save(self, key, value):
        path = self._path(key)
        temp = None
        try:
            raw = msgspec.msgpack.encode(value)
            with NamedTemporaryFile(dir=self.root, delete=False) as f:
                temp = f.name
                f.write(sha(path.name.encode() + raw).encode() + raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, path)
        except (OSError, ValueError, TypeError):
            if temp:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
            return False
        return True

    def restore_minutes(self, book, name, available):
        """只取私有目录内按原规格验证的实收分钟。历史代理的标签和计算结果不进入实时输入。"""
        spec = book.specs[name]
        current = self.read(["live-minutes", spec], tuple[dict[int, PublicMinute], int])
        history = self.read(["bars", spec], AssetData)
        target = book.cache[name]
        listed, face, lot, tick = _grid(name, spec)
        left = book.first + book.prefix[name] * MINUTE
        with localcontext(_EXACT):
            for page in (current, (history.bars, history.conflict) if history else None):
                if not page:
                    continue
                bars, conflict = page
                if left <= conflict < book.end:
                    book.conflicts[name] = max(book.conflicts.get(name, 0), conflict)
                for ts, b in bars.items():
                    if not (
                        left <= ts < book.warm_end
                        and ts >= listed
                        and ts % MINUTE == 0
                        and b.symbol == name
                        and b.open_ms == ts
                        and 0 <= b.uncertainty_ms <= 1001
                        and b.close_ms <= b.received_ms - b.uncertainty_ms
                        and b.received_ms <= b.ready_ms
                        and b.available_ms <= available
                    ):
                        continue
                    try:
                        prices = b.open, b.high, b.low, b.close
                        if not (
                            0 < b.low <= b.open <= b.high
                            and b.low <= b.close <= b.high
                            and all(x % tick == 0 for x in prices)
                            and b.contracts % lot == 0
                            and b.contracts * face == b.base_volume
                            and (
                                (
                                    b.contracts == b.base_volume == b.quote_volume == 0
                                    and b.high == b.low
                                )
                                or (
                                    b.contracts > 0
                                    and b.low * b.base_volume
                                    <= b.quote_volume
                                    <= b.high * b.base_volume
                                )
                            )
                        ):
                            continue
                    except ArithmeticError:
                        continue
                    if not target.setdefault(ts, b)._same_trade(b):
                        book.conflicts[name] = max(book.conflicts.get(name, 0), ts)
                        book.dirty.add(name)

    def settled(self, spec, start, end, expected, verify, available):
        old = self.read(["live-settled", spec], tuple[FeeRead, ...])
        if not old:
            return None
        rows = {x.value.funding_ms: x for x in old}
        if len(rows) != len(old) or set(verify) != set(expected):
            return None
        require(all(ts in verify for ts in rows if start < ts <= end), "历史结算时点发生更正")
        for ts in expected:
            if ts not in rows:
                continue
            read = rows[ts]
            f = read.value
            if (
                f.symbol != spec["instId"]
                or f.source != "history"
                or read.ready_ms + f.uncertainty_ms > available
            ):
                return None
            require(f.realized_rate == verify[ts], "历史结算值发生更正")
        if all(ts in rows for ts in expected):
            return tuple(rows[ts] for ts in reversed(expected))
        return None

    def restore(self, asset):
        data = self.read(["bars", asset.spec], AssetData)
        if (
            data is None
            or not all(
                b.symbol == asset.spec["instId"] and t == b.open_ms for t, b in data.bars.items()
            )
            or not all(
                f.symbol == asset.spec["instId"] and t == f.funding_ms and f.source == "history"
                for t, (f, _) in data.fees.items()
            )
        ):
            return 0
        asset.bars, asset.fees, asset.prior = data.bars, data.fees, data.prior
        asset.anchor, asset.until, asset.conflict = data.anchor, data.until, data.conflict
        asset.rechecked = data.rechecked
        return len(asset.bars)

    def checkpoint(self, asset):
        return self.save(
            ["bars", asset.spec],
            AssetData(
                asset.bars,
                asset.fees,
                asset.prior,
                getattr(asset, "anchor", None),
                asset.until,
                asset.conflict,
                asset.rechecked,
            ),
        )

    def baseline(self, pair, stamp, slot, compute):
        key = ["replay", pair.materials.digest, stamp]
        binding = sha(
            msgspec.msgpack.encode(
                (slot.window.digest, slot.labels, slot.excluded, slot.labels_received_ms)
            )
        )
        cached = self.read(key, tuple[str, Baseline])
        if cached and cached[0] == binding:
            cached[1].verify(stamp, pair.materials)
            return cached[1]
        row = compute()
        row.verify(stamp, pair.materials)
        require(self.save(key, (binding, row)), "历史检查点未落盘")
        return row
