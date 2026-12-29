"""ProvMO 0.1 双周期纯数据候选。只使用客户端审核过的固定提交与摘要。"""

import json
import math
import os

from autosali import demo_three as three
from autosali.demo_history import WEIGHTS

from .model_source import API, RAW, ModelSource
from .payload import MODEL_FILES, PIN, decode, read, require, sha, trusted, unpack

COMMIT = "a541f31c92301139ac9a4ca3c4e2c277d26b33e7"
INDEX = "20cc3ef35c62744ff70a38c156396bac175a82e60d48911ff9d3a3d5d09abfce"
PACKAGE = "7f62bf637467a1e6e14b549ccc983c51601d85b2c740fbc398e82d9a9742002d"
MANIFEST = "b28c957980b639d37c48bb1bc69b6de1570e01ad9fe755ef795e123001320b03"
BUILD = "0.1-unified-r1"
NAME = "ProvMO-0.1-unified-r1.zip"
SIZE = 411645
LOCK = "prediction.lock"


def _vectors(models, rows):
    # 已登记样本与合成分钟线只校验读取器。公开软件仅保留预期输出摘要。
    daily = models["daily"]
    require(len(rows) == 2800 and daily["purpose"] == "offline_history_only")
    for key, expected in (
        (
            "BTC-USDT-SWAP@2024-09-01",
            "e56c8b6467360f4cc37c00e14ba3ef08d117e5c51b4a5aff46b65d2b0962a7bc",
        ),
        (
            "ETH-USDT-SWAP@2024-10-15",
            "ff3434e785e7e141d2367fbd08d0d846c42c243779ded5066fb4aafd6af4f030",
        ),
    ):
        terms = [
            w * max(-6, min(6, (v - c) / s))
            for w, v, c, s in zip(
                daily["weights"], rows[key], daily["center"], daily["scale"], strict=True
            )
        ]
        p = 1 / (1 + math.exp(-math.fsum([daily["intercept"], *terms])))
        trusted(f"{p:.12f}".encode(), expected)
    for sign, expected in (
        (1, "7e888ef0c00af251b79f0daf03cad25da222ed31dae205b6f0a2a7f37d7d422e"),
        (-1, "7baac5d07af0b9d20b321d35d7c08128f6473e9b1baa4b4eb44cfcbb74c0f72b"),
    ):
        outputs = three.score(
            models["3m"],
            1798761600000,
            [10000 + sign * (7 * i + i % 3) for i in range(31)],
            [20 + i % 5 for i in range(31)],
        )
        trusted(",".join(f"{v:.10f}" for v in outputs).encode(), expected)


def verify(index, raw):
    trusted(index, INDEX)
    info = decode(index)
    require(
        info["filename"] == NAME
        and info["build"] == BUILD
        and info["revision"] == 1
        and info["channel"] == "unified-candidate"
        and info["schema"] == "provmo.unified.index.v1"
        and info["bytes"] == len(raw) == SIZE
        and info["sha256"] == PACKAGE
        and info["manifest_sha256"] == MANIFEST
        and info["execution_enabled"] is False
    )
    trusted(raw, PACKAGE)
    files = unpack(raw)
    require(set(files) == MODEL_FILES | {"manifest.json"})
    trusted(files["manifest.json"], MANIFEST)
    meta = decode(files["manifest.json"])
    require(
        meta["schema"] == "provmo.unified.v1"
        and meta["heads"] == info["heads"]
        and meta["build"] == BUILD
        and meta["execution_enabled"] is False
    )
    for name in MODEL_FILES:
        require(meta["members"][name] == {"bytes": len(files[name]), "sha256": sha(files[name])})
    models = decode(files["model.json"])
    for head, weights, source, horizon, options in (
        ("daily", WEIGHTS, PIN, 86400, {"separators": (",", ":")}),
        ("3m", three.WEIGHTS, three.PIN, 180, {"indent": 2}),
    ):
        spec = meta["heads"][head]
        require(
            spec["model_sha256"] == weights
            and spec["source_sha256"] == source
            and spec["horizon_seconds"] == horizon
        )
        original = (
            json.dumps(models[head], sort_keys=True, ensure_ascii=False, allow_nan=False, **options)
            + "\n"
        )
        trusted(original.encode(), weights)
    _vectors(models, decode(files["inputs.json"])["daily"]["features_by_id"])
    return models


def state(home):
    root = home / "updates"
    require(home.is_absolute() and not home.is_symlink() and not root.is_symlink())
    index = root / "state.json"
    if not os.path.lexists(index):
        return None
    pin = decode(read(index, 131072)).get("unified")
    require(pin in (None, "disabled", PACKAGE))
    return pin


def cached(home):
    root = home / "updates" / "unified"
    require(not root.is_symlink())
    return verify(read(root / "current.json", 4096), read(root / NAME, SIZE))


def install(manager, *, withdraw):
    from autosali.local import exclusive, private

    from .manager import atomic

    require(state(manager.home) in (None, "disabled", PACKAGE))
    if withdraw:
        with exclusive(manager.home, LOCK):
            require(manager.state.get("unified") == PACKAGE)
            manager.commit(
                "model",
                "已停用 ProvMO，保留历史资料。",
                unified="disabled",
                researchModel=None,
                priorResearch=None,
            )
        return "已停用 ProvMO 的两个预测时效，本机资料仍保留。"
    require(manager.state.get("model") in (None, PIN), "请先核对本机 Daily 版本，禁止隐式降级。")
    root = private(manager.space / "unified")
    try:
        cached(manager.home)
    except (OSError, ValueError):
        manager.progress("正在通过已有只读授权核对 ProvMO 0.1 双周期候选")
        source = ModelSource()
        require(source.identity() is True)

        def fetch(name, limit):
            return source._read(
                API, f"/contents/research/unified/candidate/{name}?ref={COMMIT}", RAW, limit
            )

        index = fetch("current.json", 4096)
        trusted(index, INDEX)
        raw = fetch(NAME, SIZE)
        verify(index, raw)
        with exclusive(manager.home, LOCK):
            atomic(root / NAME, raw)
            atomic(root / "current.json", index)
    with exclusive(manager.home, LOCK):
        cached(manager.home)
        manager.commit("model", "ProvMO 0.1 双周期 r1 已核验，未启动会话。", unified=PACKAGE)
    return "本机 ProvMO 0.1 已支持 24 小时和 180 秒。切换无需下载，模拟运行须另行确认。"
