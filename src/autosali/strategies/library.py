"""把小型、不可变的策略对象与选择记录作为一个快照原子提交。"""

import fcntl
import os
import stat
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

from autosali.settings import setting
from autosali.updates import components
from autosali.updates.payload import decode, read, require, sha

from . import source
from .contract import (
    APP,
    BASELINE,
    CHANGED,
    INVALID,
    FrozenStrategy,
    encode,
    fields,
    matches,
    semver,
)
from .portfolio import INDEX_V2, INDEX_V3, INDEX_V4, ORIGINS, PROFILES
from .portfolio import directory as catalog

COMPONENT_FILE = "library-components.json"
PROFILE_FILE = "library-0.6.json"
FILE = "library.json"
PORTFOLIO_FILE = "library-v2.json"
EXIT_FILE = "library-v4.json"
FIVE_FILE = "library-v3.json"
MAX_STATE = 256 * 1024
STORAGE = "策略库损坏或目录权限异常，已停止操作"
CONFIRM = "请重新核对并单独确认策略"


def _private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        STORAGE,
    )
    return path


def _load(path):
    if not os.path.lexists(path):
        return {"schema": 1, "release": None, "installed": {}, "selected": None, "previous": None}
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o600,
        STORAGE,
    )
    envelope = decode(read(path, MAX_STATE))
    fields(envelope, "state", "checksum")
    state = envelope["state"]
    require(sha(encode(state)) == envelope["checksum"], STORAGE)
    return state


def _commit(folder, state):
    raw = encode({"state": state, "checksum": sha(encode(state))})
    require(len(raw) <= MAX_STATE, STORAGE)
    temp = folder / (uuid4().hex + ".pending")
    with os.fdopen(
        os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as f:
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            index = (state["release"] or {}).get("manifest", {})
            name = {INDEX_V4: EXIT_FILE, INDEX_V3: FIVE_FILE, INDEX_V2: PORTFOLIO_FILE}.get(
                index.get("schema"), FILE
            )
            target = {2: PROFILE_FILE, 3: COMPONENT_FILE}.get(state["schema"], name)
            os.replace(temp, folder / target)
        finally:
            temp.unlink(missing_ok=True)


def _components(release):
    signed = (release or {}).get("components")
    if signed is None:
        return None
    fields(signed, "digest", "index")
    require(sha(encode(signed["index"])) == signed["digest"], STORAGE)
    return signed["index"]


def _rules(state):
    fields(state, "schema", "release", "installed", "selected", "previous")
    require(type(state["schema"]) is int and state["schema"] in (1, 2, 3), STORAGE)
    release = state["release"]
    rules = {BASELINE.digest: BASELINE}
    if release is not None:
        fields(release, "manifest", "commit", *(["components"] if state["schema"] == 3 else []))
        matches(release["commit"], "[a-f0-9]{40}")
        rules = catalog(release["manifest"])
    if state["schema"] >= 2:
        rules = {key: rule for key, rule in PROFILES.items() if ORIGINS[key].digest in rules}
    if state["schema"] == 3:
        entries = components.catalog(_components(release), "strategy")
        for key, entry in entries.items():
            manifest = entry["manifest"]
            require(
                not any(
                    (r.id, r.version) == (manifest["id"], manifest["version"])
                    for r in rules.values()
                ),
                "与已登记策略身份冲突",
            )
            if not components.reason("strategy", manifest):
                rules[key] = components.verify(encode(manifest), entry, "strategy")
    require(type(state["installed"]) is dict, STORAGE)
    for digest, commit in state["installed"].items():
        require(digest in rules and digest != BASELINE.digest, STORAGE)
        matches(commit, "[a-f0-9]{40}")
    installed = state["installed"].keys() | ({BASELINE.digest} & rules.keys())
    for key in ("selected", "previous"):
        require(state[key] is None or state[key] in installed, STORAGE)
    return rules


def _report(state):
    rules = _rules(state)
    rows = []
    release = state["release"]
    for digest, rule in rules.items():
        built_in = rule == BASELINE
        origin = state["installed"].get(digest)
        newer = any(
            r.id == rule.id and semver(r.version) > semver(rule.version) and r.compatible
            for r in rules.values()
        )
        rows.append(
            dict(
                rule.entry(),
                installed=built_in or origin is not None,
                compatible=rule.compatible,
                newerAvailable=newer,
                commit=None if built_in else origin or release["commit"],
                **({"sourceDigest": ORIGINS[digest].digest} if digest in ORIGINS else {}),
            )
        )
    extra = {}
    if state["schema"] == 3:
        index = _components(release)
        extra = {
            "protocol": components.PROTOCOL,
            "componentRevision": index["revision"],
            "unsupported": [
                {
                    "id": e["manifest"]["id"],
                    "version": e["manifest"]["version"],
                    "digest": e["digest"],
                    "reason": reason,
                }
                for e in index["entries"]
                if (reason := components.reason("strategy", e["manifest"]))
            ],
        }
    return {
        **extra,
        "app": APP,
        "token": sha(encode(state)),
        "selected": state["selected"],
        "previous": state["previous"],
        "rows": rows,
        "revision": release["manifest"]["revision"] if release else None,
    }


class StrategyLibrary:
    def __init__(self, home: Path):
        require(home.is_absolute() and ".." not in home.parts, STORAGE)
        self.home = home

    @contextmanager
    def _locked(self):
        require(setting("ENV", "demo") == "demo", "仅支持模拟环境")
        folder = _private(_private(self.home) / "strategies")
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            modern = semver(APP) >= (0, 6, 0)
            if modern and os.path.lexists(folder / COMPONENT_FILE):
                state = _load(folder / COMPONENT_FILE)
                require(state.get("schema") == 3, STORAGE)
                yield folder, state, _rules(state)
                return
            if modern and os.path.lexists(folder / PROFILE_FILE):
                state = _load(folder / PROFILE_FILE)
                require(state.get("schema") == 2, STORAGE)
                yield folder, state, _rules(state)
                return
            # 各代目录分别落盘。更新失败或软件回退不破坏旧选择。
            for file, schema in (
                (EXIT_FILE, INDEX_V4),
                (FIVE_FILE, INDEX_V3),
                (PORTFOLIO_FILE, INDEX_V2),
            ):
                if os.path.lexists(folder / file):
                    state = _load(folder / file)
                    require(
                        (state["release"] or {}).get("manifest", {}).get("schema") == schema,
                        STORAGE,
                    )
                    break
            else:
                state = _load(folder / FILE)
            require(state.get("schema") == 1, STORAGE)
            rules = _rules(state)
            if modern:
                # 只继承已核验的目录。旧安装和偏好不能替代新身份的单独确认。
                state = dict(state, schema=2, installed={}, selected=None, previous=None)
                rules = _rules(state)
            yield folder, state, rules
        finally:
            os.close(fd)

    def execute(self, request):
        require(setting("ENV", "demo") == "demo", "仅支持模拟环境")
        require(type(request) is dict, INVALID)
        op = request.get("op")
        require(op in ("status", "check", "install", "select", "rollback"), INVALID)
        if op in ("check", "status"):
            fields(request, "op")
        else:
            fields(request, "op", "token", "digest", "confirmed")
            require(request["confirmed"] is True, CONFIRM)
            for name in ("token", "digest"):
                matches(request[name], "[0-9a-f]{64}")

        # 网络在锁外。安装只下载一个确认过的包，重新核对来源、版本和完整内容。
        if op == "install":
            with self._locked() as (_, state, rules):
                rule = self._target(request, state, rules)
                require(rule != BASELINE and rule.digest not in state["installed"], CHANGED)
            release = source.check()
            require(release == state["release"], CHANGED)
            source.download(release["commit"], rule)
        if op == "check":
            release = source.check()

        with self._locked() as (folder, state, rules):
            if op == "status":
                return _report(state)
            if op == "check":
                current = state["release"]
                if current:
                    old, new = current["manifest"], release["manifest"]
                    require(new == old or new["revision"] > old["revision"], CHANGED)
                    # 已发布版本不可覆盖或移除，旧会话仍可按摘要恢复。
                    require(catalog(old).keys() <= catalog(new).keys(), CHANGED)
                if "components" in release:
                    require(state["schema"] >= 2, CHANGED)
                    components.advance(_components(current), _components(release), "strategy")
                    state["schema"] = 3
                else:
                    require(state["schema"] != 3, CHANGED)
                state["release"] = release
            else:
                target = self._target(request, state, rules)
                if op == "install":
                    state["installed"][target.digest] = release["commit"]
                else:
                    require(target == BASELINE or target.digest in state["installed"], CONFIRM)
                    require(target.digest != state["selected"], CHANGED)
                    if op == "rollback":
                        require(target.digest == state["previous"], CHANGED)
                    state["previous"], state["selected"] = state["selected"], target.digest
            report = _report(state)
            _commit(folder, state)
            with suppress(OSError):
                # 部分 macOS 文件系统不支持目录 fsync，数据文件已在替换前同步。
                parent = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
            return report

    @staticmethod
    def _target(request, state, rules):
        require(request["token"] == sha(encode(state)), CHANGED)
        target = rules.get(request["digest"])
        require(target and target.compatible, "策略不存在或与当前软件不兼容")
        return target

    def policy(self, digest=None, *, resume=False):
        """仅允许已确认安装的策略。新场次绑定当前偏好，恢复按原始摘要。"""
        from .intent import Policy

        with self._locked() as (_, state, rules):
            selected = state["selected"]
            if digest is None:
                digest = selected
            require(digest and (resume or digest == selected), CHANGED)
            rule = rules.get(digest)
            require(type(rule) is Policy and digest in state["installed"], "请先安装并选择意图策略")
            require(rule.digest == digest and rule.compatible, CHANGED)
            return rule

    def freeze(
        self, *, identity, view, confirmed, risk_verified, horizon_seconds, resume_record=None
    ):
        """仅由可信后台在原启动锁内调用。恢复必须传入原会话账本内的身份。"""
        require(
            confirmed is True
            and risk_verified is True
            and view.get("state") == "paused"
            and type(horizon_seconds) is int
            and horizon_seconds == 180
            and view.get("environment") == "demo"
            and view.get("source") == "okx_demo"
            and view.get("verified") is True
            and view.get("canThree") is True
            and all(
                view.get(k) is False for k in ("pending", "hasPosition", "finishing", "orderAccess")
            )
            and "startedAt" in view,
            CONFIRM,
        )
        if resume_record is not None:
            require(
                type(resume_record) is dict
                and resume_record.get("startedAt") == view["startedAt"]
                and resume_record.get("strategy") == identity
                and view.get("threeMinute") is True
                and type(view["startedAt"]) is int
                and view["startedAt"] > 0,
                CONFIRM,
            )
        else:
            require(view["startedAt"] is None, CONFIRM)
        require(type(identity) is dict, CONFIRM)
        extra = ["strategyLimit"] if "strategyLimit" in identity else []
        if "strategyProtocol" in identity:
            extra.append("strategyProtocol")
        fields(identity, "strategyId", "strategyVersion", "strategySha256", *extra)
        digest = identity["strategySha256"]
        matches(digest, "[0-9a-f]{64}")
        with self._locked() as (_, state, rules):
            require(resume_record is not None or digest == state["selected"], CONFIRM)
            require(digest in rules, CHANGED)
            require(digest == BASELINE.digest or digest in state["installed"], CHANGED)
            frozen = FrozenStrategy(rules[digest], identity.get("strategyLimit", 1))
            require(frozen.rule.compatible and frozen.identity == identity, CHANGED)
            if resume_record is not None and (
                "strategyProtocol" in identity or "entry" in resume_record
            ):
                require(encode(resume_record.get("entry")) == encode(frozen.rule.entry()), CHANGED)
            return frozen
