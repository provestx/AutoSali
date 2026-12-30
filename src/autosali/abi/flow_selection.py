"""只供宿主在会话锁内手动选择。逐次向 GitHub 复核来源，撤销集合与选择分开保存。"""

from dataclasses import dataclass
from threading import RLock

from autosali.strategies.contract import semver
from autosali.updates.payload import decode, require, sha

from . import demo_flow, flow_source
from .pair_review import Journal


@dataclass(frozen=True)
class Boundary:
    generation: int
    active_session: str | None
    reconciled: bool
    journal: Journal

    def safe(self):
        require(
            type(self.generation) is int
            and self.generation >= 0
            and self.active_session is None
            and self.reconciled is True
            and type(self.journal) is Journal
            and not self.journal.positions
            and not self.journal.pending
            and not self.journal.residual,
            "E_FLOW_BUSY 保留当前会话和保护",
        )


@dataclass(frozen=True)
class Choice:
    version: str
    commit: str
    digest: str
    selection: tuple[str, ...]


class Selection:
    """会话所有者保存快照。当前主线撤销不可用时不可开始新的会话。"""

    def __init__(self, *, current=None, previous=None, revoked=frozenset(), latest=None, lock=None):
        self._lock = lock if lock is not None else RLock()
        self._state = (current, previous, frozenset(revoked), latest)

    def snapshot(self):
        with self._lock:
            return self._state

    def _observe(self, raw):
        tip = decode(raw)
        seen = (semver(tip["version"]), tip["revision"], sha(raw))
        now = frozenset(tip["revoked"])
        with self._lock:
            current, prior, known, latest = self._state
            # 已由签名树证明的新撤销不可因版本冲突或旧件拒绝而遗失。
            self._state = current, prior, known | now, latest
            require(known <= now, "E_FLOW_REVOKED 撤销记录缩减")
            require(
                latest is None or seen[:2] > latest[:2] or seen == latest,
                "E_FLOW_ROLLBACK 主线倒退或同版改写",
            )
            self._state = current, prior, now, seen
        return now, seen

    def choose(self, *, version, expected, boundary, kernel, target_ms, rollback=False):
        """先核原件，再在调用方共享的会话锁内复读边界。首发回退到未选择，不进入 r4。"""
        with self._lock:
            current, prior, _, _ = self._state
            require(current == expected, "选择已变化")
            before = boundary()
            before.safe()
            if rollback:
                require(
                    current is not None and version == (prior.version if prior else None),
                    "无权回退到指定版本",
                )
                if prior is None:
                    self._state = (None, current, *self._state[2:])
                    return None
            else:
                require(type(version) is str and version, "请指定目标版本")
        demo_flow.operators(kernel)
        origin = flow_source.source(version, observe=self._observe)
        revoked, latest = self._observe(origin.current_manifest)
        material = demo_flow.inspect(origin.manifest, origin.read)
        selection = material.binding.digests
        candidate = Choice(version, origin.commit, material.digest, selection)
        require(not rollback or candidate == prior, "回退版本与历史选择不一致")
        require(
            not revoked.intersection((*selection, *(r["artifactSha256"] for r in material.entries)))
            and material.binding.valid(target_ms),
            "权重、策略或组件已撤销或目标格不适用",
        )
        if current and current.version == version:
            require(candidate == current, "禁止同版本覆盖")
        elif current and not rollback:
            require(semver(version) > semver(current.version), "旧版本仅允许显式回退")
        origin.confirm()
        with self._lock:
            require(
                self._state == (current, prior, revoked, latest) and before == boundary(),
                "E_FLOW_BUSY 校验期间场次或选择变化",
            )
            self._state = candidate, current if current != candidate else prior, revoked, latest
            return material
