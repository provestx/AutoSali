"""独立版本的离线数据装配。公开入口只生成 offline Round，不提供账户接口。"""

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from threading import RLock

from autosali.settings import Rejected
from autosali.strategies import source
from autosali.strategies.contract import encode, semver
from autosali.strategies.intent import Policy
from autosali.updates import components
from autosali.updates.delivery import verified_commit
from autosali.updates.payload import decode, fields, require, sha, trusted

from . import flow_source
from .flow_selection import Boundary
from .runtime import Round, Snapshot

MODES = {"3min": 180, "15min": 900, "1d": 86400}
LABEL = "ProvMO-Mode-Index-SHA256"
SCHEMA = "provmo.mode-index.v1"


@dataclass(frozen=True)
class Loaded:
    mode: str
    pins: tuple
    versions: tuple
    predictor: object
    snapshot: Snapshot
    first: int
    until: int

    def start(self, mode, target, candidates):
        require(mode == self.mode and self.first <= target < self.until, "模式或权重有效期不符")
        return Round(self.snapshot, target, candidates)


def assemble(mode, model, weights, policy, seats):
    require(mode in MODES, "未知模式")
    m, w = decode(model), decode(weights)
    fields(w, "layout", "weights", "vectors", "version", "validFromMs", "validUntilMs")
    semver(w["version"])
    h = MODES[mode]
    require(
        encode(m) == model
        and encode(w) == weights
        and m["defaultHorizonSeconds"] == h
        and len(m["heads"]) == 1
        and m["heads"][0]["horizonSeconds"] == h
        and set(w["vectors"]) == set(w["weights"]) == {str(h)},
        "模型或权重跨模式",
    )
    require(
        sha(
            encode([m[k] for k in ("id", "runtime", "heads", "native", "extrapolated", "universe")])
        )
        == w["layout"],
        "输入或参数布局变更",
    )
    raw = encode({"manifest": m, "weights": w["weights"], "vectors": w["vectors"]})
    predictor = components.verify(
        raw, {"digest": sha(raw), "bytes": len(raw), "manifest": m}, "model"
    )
    require(
        type(policy) is Policy and policy.engine == "probability-mean.v1",
        "模型只提供类别和概率，不能充当连续方向分",
    )
    snap = Snapshot(predictor.capability(h), policy, seats)
    require(
        type(w["validFromMs"]) is type(w["validUntilMs"]) is int
        and 0 < w["validFromMs"] < w["validUntilMs"] < 253402300800000,
        "权重时窗异常",
    )
    first = max(w["validFromMs"], snap.capability.first, policy.validFromMs)
    until = min(w["validUntilMs"], snap.capability.until, policy.validUntilMs)
    require(snap.capability.grid.next(first - 1) < until, "无共同有效格")
    return Loaded(
        mode,
        (sha(model), sha(weights), policy.digest),
        (m["version"], w["version"], policy.version),
        predictor,
        snap,
        first,
        until,
    )


def index(raw):
    doc = decode(raw)
    fields(doc, "schema", "scope", "revision", "entries", "revoked")
    require(
        encode(doc) == raw and doc["schema"] == SCHEMA and doc["scope"] == "offline", "目录用途不符"
    )
    components.number(doc["revision"], 1, 999999999)
    rows = doc["entries"]
    require(
        type(rows) is dict and 1 <= len(rows) <= 128 and type(doc["revoked"]) is list,
        "目录容量异常",
    )
    seen = set()
    for pin in [*rows, *doc["revoked"]]:
        require(type(pin) is str and re.fullmatch("[a-f0-9]{64}", pin), "目录摘要错误")
    for row in rows.values():
        fields(row, "role", "mode", "version")
        key = (row["role"], row["mode"], semver(row["version"]))
        require(
            key[0] in ("model", "weights") and key[1] in MODES and key not in seen,
            "角色、模式或版本冲突",
        )
        seen.add(key)
    return doc


class Unavailable(Rejected):
    """官方签名树尚未提供独立目录。"""


def discover(cache=None):
    client = flow_source._transport()
    require(client.identity() is True, "模型仓身份错误")
    record = client.main()
    commit, tree = verified_commit(record)
    body = record["commit"]["message"]
    pins = re.findall(rf"^{LABEL}: ([a-f0-9]{{64}})$", body, re.MULTILINE)
    for folder in ("releases", "mode-v1"):
        children = client._tree(tree)
        if folder == "mode-v1":
            if folder not in children and LABEL not in body and "demo-flow-v1" in children:
                flow_source._signed(record)
                raise Unavailable("正式发行树尚未提供独立目录")
            require(body.count(LABEL) == len(pins) == 1 and folder in children, "缺唯一签名目录")
        entry = children[folder]
        require(entry["mode"] == "040000" and entry["type"] == "tree")
        tree = entry["sha"]
    files = client._tree(tree)

    def fetch(name, pin, limit):
        entry = files[name]
        require(
            entry["type"] == "blob" and entry["mode"] == "100644" and 0 < entry["size"] <= limit
        )
        if cache is not None and name != "index.json":
            cached = cache.execute("SELECT data FROM parts WHERE pin=?", (pin,)).fetchone()
            if cached and len(cached[0]) == entry["size"] and sha(cached[0]) == pin:
                return cached[0]
        raw = client._blob(entry)
        trusted(raw, pin)
        if cache is not None and name != "index.json":
            with cache:
                cache.execute("INSERT OR REPLACE INTO parts VALUES(?,?)", (pin, raw))
        return raw

    doc = index(fetch("index.json", pins[0], 131072))
    strategies = source.check()["components"]
    rules = components.catalog(strategies["index"], "strategy")

    def load(mode, pins, seats):
        require(len(pins) == 3 and not set(pins).intersection(doc["revoked"]), "已撤销")
        parts = []
        for role, pin in zip(("model", "weights"), pins[:2], strict=True):
            row = doc["entries"][pin]
            require((row["role"], row["mode"]) == (role, mode), "发行模式不符")
            data = fetch(pin + ".json", pin, 2**21)
            require(decode(data)["version"] == row["version"], "发行版本不符")
            parts.append(data)
        policy = Policy.parse(rules[pins[2]]["manifest"])
        require(policy.digest == pins[2])
        return assemble(mode, *parts, policy, seats)

    return commit, doc, strategies, load


class Slots:
    """在宿主会话锁内比较代次并原子切换。每次启用、回退重新查验受信来源。"""

    def __init__(self, path, lock=None):
        self.path = path
        self.lock = lock or RLock()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS parts(pin TEXT PRIMARY KEY,data BLOB NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS choices(mode TEXT PRIMARY KEY,g INTEGER,current BLOB,prior BLOB)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS heads(id INTEGER PRIMARY KEY,models BLOB,strategies BLOB)"
            )

    def snapshot(self, mode):
        require(mode in MODES)
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT g,current,prior FROM choices WHERE mode=?", (mode,)
            ).fetchone() or (0, None, None)

    def resume(self, mode, expected, boundary, target):
        """重启后复验原选择，不移动前代。"""
        g, current, _ = self.snapshot(mode)
        require(g == expected and current is not None, "原选择已改变或不存在")
        pins, seats = decode(current)
        return self.choose(mode, g, boundary, target, pins=pins, seats=seats)

    def choose(self, mode, expected, boundary, target, *, pins=None, seats=5, rollback=False):
        before = boundary()
        before.safe()
        finish = self.stage(mode, expected, target, pins=pins, seats=seats, rollback=rollback)
        with self.lock:
            after = boundary()
            after.safe()
            require(type(before) is type(after) is Boundary and before == after, "场次已变化")
            return finish()

    def stage(self, mode, expected, target, *, pins=None, seats=5, rollback=False):
        """后台只写已核验缓存及不可倒退水位。调用方须在空场锁内提交。"""
        require(type(rollback) is bool and type(expected) is int and expected >= 0)
        if not rollback:
            require(type(pins) in (tuple, list) and len(pins) == 3)
            pins = tuple(pins)
        g, current, prior = self.snapshot(mode)
        require(
            g == expected and (not rollback or prior is not None and pins is None),
            "代次变化或无同模式前代",
        )
        if rollback:
            pins, seats = decode(prior)
        with closing(sqlite3.connect(self.path)) as db:
            _, doc, strategies, load = discover(db)
            with db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT models,strategies FROM heads WHERE id=1").fetchone()
                new = (doc, strategies["index"])
                if old:
                    for raw, head in zip(old, new, strict=True):
                        previous = decode(raw)
                        require(
                            raw == encode(head) or previous["revision"] < head["revision"],
                            "目录倒退或同版改写",
                        )
                    previous = decode(old[0])
                    require(
                        previous["entries"].items() <= doc["entries"].items()
                        and set(previous["revoked"]) <= set(doc["revoked"]),
                        "目录历史被覆盖",
                    )
                    prior_rules = components.catalog(decode(old[1]), "strategy")
                    require(
                        prior_rules.items() <= components.catalog(new[1], "strategy").items(),
                        "策略历史被覆盖",
                    )
                db.execute("INSERT OR REPLACE INTO heads VALUES(1,?,?)", tuple(map(encode, new)))
            result = load(mode, pins, seats)
            require(
                result.pins == tuple(pins)
                and result.snapshot.valid(target)
                and result.first <= target < result.until,
                "组合当前无效",
            )

        def finish():
            with closing(sqlite3.connect(self.path, timeout=0.05)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                require(
                    db.execute("SELECT models,strategies FROM heads WHERE id=1").fetchone()
                    == tuple(map(encode, new)),
                    "场次或目录已变化",
                )
                stored = db.execute("SELECT g FROM choices WHERE mode=?", (mode,)).fetchone()
                require((stored or (0,))[0] == g, "选择已变化")
                if current == encode([pins, seats]):
                    return result
                db.execute(
                    "INSERT OR REPLACE INTO choices VALUES(?,?,?,?)",
                    (mode, g + 1, encode([pins, seats]), current),
                )
            return result

        return finish
