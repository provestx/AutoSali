"""策略与预测能力各自由发行方签名。安装只保存数据，启用前重新验证两个来源。"""

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass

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
        and _strings(x["requires"]) == FEATURES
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
    # 不允许签发方在两个目录的下载间隙换头后继续安装。
    current = decode(source._get(source.HEAD, 131072))
    require(
        current["name"] == source.BRANCH
        and _signed(current["commit"], STRATEGY) == (commit, pin)
        and _signed(client.main(), MODEL) == (origin, grant),
        "发行来源变化，请重新检查",
    )
    return strategies, grants, (commit, origin)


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

    def frozen(self, budget):
        require(budget in self.sizing, "预算未获授权")
        return {
            "protocol": PROTOCOL,
            "module": self.key,
            "policy": self.rule.digest,
            "engine": self.engine,
            "grant": self.grant,
            "budget": budget,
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
    from autosali.abi.contracts import OPEN, symbols

    _, model, weights, _ = material.entries
    revoked = set(strategies["revoked"] + grants["revoked"])
    matches = [x for x in grants["entries"] if x["manifest"] == material.digest]
    require(len(matches) == 1, "没有此模型的唯一模拟授权")
    g = matches[0]
    fields(
        g,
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
    require(
        {DEFAULT} <= budgets <= {DEFAULT, CASH}
        and BASE <= available <= set.union(*ENGINES.values()),
        "未知预算或能力",
    )
    result = {}
    seen = set()
    for row in strategies["entries"]:
        fields(row, "module", "policy")
        m = row["module"]
        fields(
            m,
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
        key = sha(encode(m))
        identity = (m["id"], semver(m["version"]))
        require(
            identity not in seen and sha(encode(row["policy"])) == m["policySha256"],
            "策略身份冲突或原件变化",
        )
        seen.add(identity)
        if (
            revoked.intersection((key, m["policySha256"]))
            or m["engine"] not in ENGINES
            or not (semver(m["minProtocol"]) <= semver(PROTOCOL) < semver(m["beforeProtocol"]))
        ):
            continue
        rule = group_policy(row["policy"])
        require(
            m["schema"] == "strategy.module.v1"
            and (rule.id, rule.version) == (m["id"], m["version"])
            and rule.digest == m["policySha256"],
            "策略原件身份不符",
        )
        ops = _strings(m["operations"])
        sizing = _strings(m["sizing"])
        if not (
            ENGINES[m["engine"]] <= _strings(m["predictions"]) <= available
            and _strings(m["requires"]) == FEATURES
            and {"open", "hold", "exit"} <= ops <= OPS
            and DEFAULT in sizing & budgets
            and sizing <= {DEFAULT, CASH}
            and rule.universe == OPEN
            and rule.allowExtrapolation
            and rule.targetBps <= 400
            and rule.validFromMs <= target < rule.validUntilMs
        ):
            continue
        if m["engine"] == "relative.v1" and (
            rule.digest != material.entries[3]["artifactSha256"] or sizing != {DEFAULT}
        ):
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
        strategies, grants, origins = discover()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for i, doc in enumerate((strategies, grants)):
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
        require(module and module.frozen(choice["budget"]) == choice, "所选模块或授权已变化")
        with closing(sqlite3.connect(self.path)) as db:
            self.verify(db, module)
            require(
                db.execute("SELECT active FROM selection WHERE id=1").fetchone() == (module.key,),
                "请重新选择策略",
            )
        return module


def valid_choice(row):
    return (
        type(row) is dict
        and set(row) == {"protocol", "engine", "module", "policy", "budget", "grant"}
        and all(type(x) is str for x in row.values())
        and row["protocol"] == PROTOCOL
        and row["engine"] in ENGINES
        and row["budget"] in (DEFAULT, CASH)
        and (row["budget"] == DEFAULT or row["engine"] == "directional.v1")
        and all(re.fullmatch(PIN, row[k]) for k in ("module", "policy", "grant"))
    )
