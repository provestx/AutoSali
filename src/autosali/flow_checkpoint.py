"""私有公开行情缓存。只存纯数据，不持有授权、账户或实收回执。"""

import os
from tempfile import NamedTemporaryFile

import msgspec

from .abi.flow_history import Baseline
from .abi.public_funding import Funding
from .abi.public_minutes import PublicMinute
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
            if path.is_symlink() or path.stat().st_size > 8 * 1024**2:
                return None
            data = path.read_bytes()
            if data[:64] != sha(path.name.encode() + data[64:]).encode():
                return None
            return msgspec.msgpack.decode(data[64:], type=kind)
        except (OSError, ValueError, TypeError, msgspec.DecodeError):
            return None

    def save(self, key, value):
        path = self._path(key)
        raw = msgspec.msgpack.encode(value)
        try:
            with NamedTemporaryFile(dir=self.root, delete=False) as f:
                f.write(sha(path.name.encode() + raw).encode() + raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, path)
        except OSError:
            return False
        return True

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
