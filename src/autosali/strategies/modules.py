"""策略与预测能力各自由发行方签名。安装只保存数据，启用前重新验证两个来源。"""

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace

from autosali.abi import flow_install, flow_source
from autosali.abi.compatibility import group_policy
from autosali.demo_three_strategy import CASH
from autosali.updates.delivery import verified_commit
from autosali.updates.payload import decode, fields, require, sha, trusted

from . import source
from .contract import encode, semver

PROTOCOL = "1.0.0"
DEFAULT = "strategy.default"
BASE = {"probability.900", "mean.900", "quantiles.900", "risk.capacity"}
ENGINES = {"directional.v1": BASE, "relative.v1": BASE | {"relative.hedge"}}
OPS = {"open", "hold", "reduce", "exit"}
FEATURES = {"intent.groups.v1", "journal.cumulative.v1", "risk.isolated.v1"}
BOUNDED = "net.deficit.v1"
CONFIRM = "direction.confirm.1800.v1"
PIN = r"[a-f0-9]{64}"
SCOPE = "okx-demo"
STRATEGY = "AutoSali-Modules-SHA256"
MODEL = "ProvMO-Forecast-Grants-SHA256"


def _signed(record, label):
    commit, _ = verified_commit(record)
    body = record["commit"]["message"]
    if label not in body:
        return commit, None
    matches = re.findall(rf"^{label}: ({PIN})$", body, re.MULTILINE)
    require(len(matches) == body.count(label) == 1, "模块目录签名缺失或重复")
    return commit, matches[0]


def _index(raw, pin, schema):
    trusted(raw, pin)
    doc = decode(raw)
    fields(doc, "schema", "revision", "scope", "entries", "revoked")
    require(
        encode(doc) == raw
        and doc["schema"] == schema
        and doc["scope"] == SCOPE
        and type(doc["revision"]) is int
        and doc["revision"] > 0
        and type(doc["entries"]) is list
        and len(doc["entries"]) <= 128
        and type(doc["revoked"]) is list
        and all(type(p) is str and re.fullmatch(PIN, p) for p in doc["revoked"]),
        "模块目录无效",
    )
    return doc


def check_entry(row, grant):
    from autosali.abi.contracts import OPEN, symbols
    from autosali.abi.demo_flow import OPERATORS

    if grant:
        fields(
            row,
            "manifest",
            "model",
            "weights",
            "operators",
            "native",
            "provides",
            "sizing",
            "first",
            "until",
            "protocol",
        )
        require(
            all(re.fullmatch(PIN, row[k]) for k in ("manifest", "model", "weights"))
            and row["operators"] == sha(encode(OPERATORS))
            and row["protocol"] == PROTOCOL
            and type(row["first"]) is type(row["until"]) is int
            and 0 < row["first"] < row["until"] < 253402300800000
            and BASE <= _strings(row["provides"]) <= set.union(*ENGINES.values())
            and {DEFAULT} <= _strings(row["sizing"]) <= {DEFAULT, CASH},
            "授权能力不匹配",
        )
        symbols(row["native"])
        return row["manifest"]
    fields(row, "module", "policy")
    x = row["module"]
    fields(
        x,
        "schema",
        "id",
        "version",
        "minProtocol",
        "beforeProtocol",
        "predictions",
        "requires",
        "operations",
        "sizing",
        "engine",
        "policySha256",
    )
    rule = group_policy(row["policy"])
    require(
        x["schema"] == "strategy.module.v1"
        and rule.digest == x["policySha256"]
        and (rule.id, rule.version) == (x["id"], x["version"])
        and semver(x["minProtocol"]) <= semver(PROTOCOL) < semver(x["beforeProtocol"])
        and (
            _strings(x["requires"]) == FEATURES
            or _strings(x["requires"]) in (FEATURES | {BOUNDED}, FEATURES | {BOUNDED, CONFIRM})
            and x["engine"] == "directional.v1"
            and x["sizing"] == [DEFAULT]
            and 1 <= rule.maxPositions <= 5
            and rule.floorBps == 0
        )
        and x["engine"] in ENGINES
        and _strings(x["predictions"]) == ENGINES[x["engine"]]
        and {"open", "hold", "exit"} <= _strings(x["operations"]) <= OPS
        and {DEFAULT}
        <= _strings(x["sizing"])
        <= ({DEFAULT, CASH} if x["engine"] == "directional.v1" else {DEFAULT})
        and rule.targetBps <= 400
        and rule.universe == OPEN
        and rule.allowExtrapolation,
        "策略能力不匹配",
    )
    return rule.id, rule.version


def validate_registry(raw, pin, index):
    doc = _index(raw, pin, "strategy.registry.v1")
    policies = {
        x["manifest"].get("intentSha256", x["digest"]): x["manifest"].get("intent", x["manifest"])
        for x in index["entries"]
    }
    seen = set()
    for row in doc["entries"]:
        identity = check_entry(row, False)
        require(
            identity not in seen and policies.get(row["module"]["policySha256"]) == row["policy"],
            "模块与签名参数目录不符",
        )
        seen.add(identity)
    return doc


def discover():
    head = decode(source._get(source.HEAD, 131072))
    require(head["name"] == source.BRANCH)
    commit, pin = _signed(head["commit"], STRATEGY)
    require(pin, "正式策略目录尚未签发独立模块")
    root = f"https://raw.githubusercontent.com/{source.REPO}/{commit}/strategies/components-v1/modules.json"
    release = source.check()
    require(release["commit"] == commit, "策略签名来源已改变")
    strategies = validate_registry(source._get(root, 524288), pin, release["components"]["index"])
    client = flow_source._transport()
    require(client.identity() is True)
    record = client.main()
    origin, grant = _signed(record, MODEL)
    require(grant, "模型发行方尚未授权独立策略")
    tree = record["commit"]["tree"]["sha"]
    for folder in ("releases", "forecast-v1"):
        entry = client._tree(tree)[folder]
        require(entry["type"] == "tree" and entry["mode"] == "040000")
        tree = entry["sha"]
    entry = client._tree(tree)["grants.json"]
    require(entry["type"] == "blob" and entry["mode"] == "100644" and 0 < entry["size"] <= 524288)
    grants = _index(client._blob(entry), grant, "forecast.grants.v1")
    extra = ()
    _, strategy_pin = _signed(head["commit"], "AutoSali-Explore-SHA256")
    _, model_pin = _signed(record, "ProvMO-Explore-SHA256")
    if strategy_pin and model_pin:
        try:
            entry = client._tree(tree)["explore.json"]
            require(
                entry["type"] == "blob"
                and entry["mode"] == "100644"
                and 0 < entry["size"] <= 524288
            )
            extra = (
                _index(
                    source._get(root.replace("/modules.json", "/explore.json"), 524288),
                    strategy_pin,
                    "explore.registry.v1",
                ),
                _index(client._blob(entry), model_pin, "explore.registry.v1"),
            )
        except (ValueError, KeyError, TypeError, OSError, RuntimeError):
            # 独立扩展不可用时保留原策略。已确认的扩展请求仍须精确匹配，不降级执行。
            extra = ()
    # 不允许签发方在两个目录的下载间隙换头后继续安装。
    current = decode(source._get(source.HEAD, 131072))
    require(
        current["name"] == source.BRANCH
        and _signed(current["commit"], STRATEGY) == (commit, pin)
        and _signed(client.main(), MODEL) == (origin, grant),
        "发行来源变化，请重新检查",
    )
    return strategies, grants, (commit, origin), *extra


@dataclass(frozen=True)
class Module:
    key: str
    engine: str
    rule: object
    sizing: tuple
    grant: str
    native: tuple
    first: int
    until: int
    operations: tuple
    data: bytes
    exploration: object = None
    fixed: bool = False
    bounded: object = None
    confirm: bool = False

    def offer(self):
        w = self.exploration
        if not w:
            return None
        return {
            "pin": w.pin,
            "grossBps": w.gross_bps,
            "deficitBps": w.loss_bps,
            "symbolBps": w.review.perSymbolBps,
            "adds": w.adds,
            "maintainBps": w.inventory.maintainBps,
            "stopBps": w.inventory.stopBps,
            "takeBps": w.inventory.takeBps,
        }

    def confirmed(self, choice):
        result = self.frozen(choice["budget"])
        if "explore" in choice:
            require(
                choice["budget"] == CASH and self.exploration, "探索授权已变化，请重新检查策略目录"
            )
            result["explore"] = self.offer()
        return result

    def frozen(self, budget):
        require(budget in self.sizing, "预算未获授权")
        return {
            "protocol": PROTOCOL,
            "module": self.key,
            "policy": self.rule.digest,
            "engine": self.engine,
            "grant": self.grant,
            "budget": budget,
            **(
                {
                    "bounded": {
                        "pin": self.bounded.pin,
                        **(
                            {"existingIsolatedLeverage": list(self.bounded.levels)}
                            if self.bounded.levels != (1,)
                            else {}
                        ),
                        "deficitBps": self.bounded.loss_bps,
                        "targetBps": self.rule.targetBps,
                        **(
                            {"maxSeats": self.bounded.seats, "grossBps": self.bounded.gross_bps}
                            if self.bounded.seats > 1
                            else {}
                        ),
                    }
                }
                if self.bounded
                else {}
            ),
        }


def _strings(values):
    require(
        type(values) is list
        and values
        and all(type(x) is str for x in values)
        and len(values) == len(set(values)),
        "模块能力重复或缺失",
    )
    return set(values)


def resolve(material, strategies, grants, target):
    from autosali.abi.contracts import symbols

    _, model, weights, _ = material.entries
    revoked = set(strategies["revoked"] + grants["revoked"])
    matches = [x for x in grants["entries"] if x["manifest"] == material.digest]
    require(len(matches) == 1, "没有此模型的唯一模拟授权")
    g = matches[0]
    check_entry(g, True)
    grant = sha(encode(g))
    from autosali.abi.demo_flow import OPERATORS

    require(
        g["model"] == model["artifactSha256"]
        and g["weights"] == weights["artifactSha256"]
        and g["operators"] == sha(encode(OPERATORS))
        and g["protocol"] == PROTOCOL
        and type(g["first"]) is type(g["until"]) is int
        and g["first"] <= target < g["until"]
        and material.binding.valid(target)
        and material.binding.scope == SCOPE
        and g["native"] == model["spec"]["native"]
        and not revoked.intersection(
            (grant, material.digest, g["model"], g["weights"], g["operators"], *OPERATORS.values())
        ),
        "模拟授权不匹配或已撤销",
    )
    native = symbols(g["native"])
    available = _strings(g["provides"])
    budgets = _strings(g["sizing"])
    result = {}
    seen = set()
    for row in strategies["entries"]:
        identity = check_entry(row, False)
        require(identity not in seen, "模块发行身份冲突")
        seen.add(identity)
        m = row["module"]
        key = sha(encode(m))
        rule = group_policy(row["policy"])
        if (
            revoked.intersection((key, rule.digest))
            or not rule.validFromMs <= target < rule.validUntilMs
        ):
            continue
        ops = set(m["operations"])
        sizing = set(m["sizing"])
        if not set(m["predictions"]) <= available:
            continue
        if m["engine"] == "relative.v1" and rule.digest != material.entries[3]["artifactSha256"]:
            continue
        result[key] = Module(
            key,
            m["engine"],
            rule,
            tuple(sorted(sizing & budgets)),
            grant,
            native,
            max(g["first"], rule.validFromMs),
            min(g["until"], rule.validUntilMs),
            tuple(sorted(ops)),
            encode(row),
            fixed=BOUNDED in m["requires"],
            confirm=CONFIRM in m["requires"],
        )
    return result


class Library:
    def __init__(self, path=None):
        self.path = path or flow_install.directory().parent.parent / "modules.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS identities(name TEXT,version TEXT,pin TEXT,PRIMARY KEY(name,version))"
            )
            db.execute("CREATE TABLE IF NOT EXISTS library(pin TEXT PRIMARY KEY,data BLOB)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS selection(id INTEGER PRIMARY KEY,g INTEGER,active TEXT,prior TEXT)"
            )
            db.execute("INSERT OR IGNORE INTO selection VALUES(1,0,NULL,NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS heads(id INTEGER PRIMARY KEY,revision INTEGER,digest TEXT,revoked BLOB)"
            )

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT g,active,prior FROM selection WHERE id=1").fetchone()

    def check(self, material, target):
        strategies, grants, origins, *extra = discover()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for i, doc in enumerate((strategies, grants, *extra)):
                prior = db.execute(
                    "SELECT revision,digest,revoked FROM heads WHERE id=?", (i,)
                ).fetchone()
                version, digest = doc["revision"], sha(encode(doc))
                if prior:
                    require(
                        (version > prior[0] or (version, digest) == prior[:2])
                        and set(decode(prior[2])) <= set(doc["revoked"]),
                        "目录倒退或撤销记录变化",
                    )
                db.execute(
                    "INSERT OR REPLACE INTO heads VALUES(?,?,?,?)",
                    (i, version, digest, encode(doc["revoked"])),
                )
        options = resolve(material, strategies, grants, target)
        if extra:
            from ..abi.explore import negotiate

            for key, module in options.items():
                if module.fixed or CASH in module.sizing:
                    window = negotiate(material, strategies, grants, module, target, *extra)
                    if module.fixed and window:
                        options[key] = replace(module, bounded=window)
                    elif window and window.inventory:
                        options[key] = replace(module, exploration=window)
        options = {k: v for k, v in options.items() if not v.fixed or v.bounded}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for module in options.values():
                identity = module.rule.id, module.rule.version
                db.execute(
                    "INSERT OR IGNORE INTO identities VALUES(?,?,?)", (*identity, module.key)
                )
                require(
                    db.execute(
                        "SELECT pin FROM identities WHERE name=? AND version=?", identity
                    ).fetchone()
                    == (module.key,),
                    "禁止同版本更换模块原件",
                )
        return options, origins

    def select(self, expected, module, *, rollback=False):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            g, current, prior = db.execute(
                "SELECT g,active,prior FROM selection WHERE id=1"
            ).fetchone()
            key = module.key if module else None
            require(
                expected == (g, current, prior)
                and key != current
                and (not rollback or (g and key == prior)),
                "选择已改变或无法回退",
            )
            if module:
                if not rollback:
                    db.execute("INSERT OR IGNORE INTO library VALUES(?,?)", (key, module.data))
                self.verify(db, module)
            db.execute(
                "UPDATE selection SET g=?,active=?,prior=? WHERE id=1", (g + 1, key, current)
            )

    @staticmethod
    def verify(db, module):
        require(
            db.execute("SELECT data FROM library WHERE pin=?", (module.key,)).fetchone()
            == (module.data,),
            "本机策略原件不符",
        )

    def load(self, material, target, choice):
        options, _ = self.check(material, target)
        module = options.get(choice["module"])
        require(
            module and valid_choice(choice) and module.confirmed(choice) == choice,
            "所选模块或授权已变化",
        )
        with closing(sqlite3.connect(self.path)) as db:
            self.verify(db, module)
            require(
                db.execute("SELECT active FROM selection WHERE id=1").fetchone() == (module.key,),
                "请重新选择策略",
            )
        return module


def valid_levels(levels):
    """仅识别签名明示的既有逐仓档位，拒绝布尔值、重复和未知档位。"""
    return (
        type(levels) is list
        and 1 <= len(levels) <= 3
        and all(type(v) is int and 1 <= v <= 3 for v in levels)
        and levels == sorted(set(levels))
    )


def valid_choice(row):
    return (
        type(row) is dict
        and set(row) - {"explore", "bounded"}
        == {"protocol", "engine", "module", "policy", "budget", "grant"}
        and all(type(x) is str for k, x in row.items() if k not in ("explore", "bounded"))
        and (
            "bounded" not in row
            or (
                row["budget"] == DEFAULT
                and row["engine"] == "directional.v1"
                and type(row["bounded"]) is dict
                and set(row["bounded"]) - {"maxSeats", "grossBps", "existingIsolatedLeverage"}
                == {"pin", "deficitBps", "targetBps"}
                and (
                    "existingIsolatedLeverage" not in row["bounded"]
                    or valid_levels(row["bounded"]["existingIsolatedLeverage"])
                )
                and type(row["bounded"]["pin"]) is str
                and re.fullmatch(PIN, row["bounded"]["pin"])
                and type(row["bounded"]["deficitBps"]) is int
                and 0 <= row["bounded"]["deficitBps"] <= 10000
                and type(row["bounded"]["targetBps"]) is int
                and 1 <= row["bounded"]["targetBps"] <= 400
                and (
                    not {"maxSeats", "grossBps"}.intersection(row["bounded"])
                    or type(row["bounded"].get("maxSeats")) is int
                    and 2 <= row["bounded"]["maxSeats"] <= 5
                    and type(row["bounded"].get("grossBps")) is int
                    and row["bounded"]["targetBps"] <= row["bounded"]["grossBps"] <= 10000
                )
            )
        )
        and ("explore" not in row or row["budget"] == CASH and _offer(row["explore"]))
        and row["protocol"] == PROTOCOL
        and row["engine"] in ENGINES
        and row["budget"] in (DEFAULT, CASH)
        and (row["budget"] == DEFAULT or row["engine"] == "directional.v1")
        and all(re.fullmatch(PIN, row[k]) for k in ("module", "policy", "grant"))
    )


def _offer(row):
    return (
        type(row) is dict
        and set(row)
        == {
            "pin",
            "grossBps",
            "symbolBps",
            "deficitBps",
            "adds",
            "maintainBps",
            "stopBps",
            "takeBps",
        }
        and type(row["pin"]) is str
        and re.fullmatch(PIN, row["pin"])
        and all(type(row[k]) is int for k in row if k != "pin")
        and 0 < row["maintainBps"] <= row["grossBps"]
        and row["adds"] in (0, 1, 2, 4)
        and 0 < row["stopBps"] <= 60
        and 0 < row["takeBps"] <= 120
        and 1 <= row["grossBps"] <= 10000
        and 1 <= row["symbolBps"] <= 2500
        and 0 <= row["deficitBps"] <= 10000
    )
