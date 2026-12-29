"""非执行 ZIP。仅读取有界、无软链接、无重名的常规文件，先验独立摘要再解析。"""

import hashlib
import io
import json
import math
import os
import plistlib
import re
import stat
import sys
import tomllib
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from autosali.settings import Rejected

from .inference import FEATURES, replay

PIN = "c0ea6557c02bf0d3df59c063fa5b51e6088e4b23ef7f6cd6923c452339fbd8c6"
LEGACY_PIN = "701c77623c565fb77934f8226ed9ad71998d8190311e0faa68e8bb103d580379"
MAX = 32 * 1024 * 1024
MODEL_FILES = {"model.json", "inputs.json", "targets.json", "evaluation.json"}
READER = (1, 0, 0)


def require(ok, msg="文件损坏或字段格式不兼容"):
    if not ok:
        raise Rejected(msg)


def fields(obj, *keys):
    require(type(obj) is dict and obj.keys() == set(keys), "组件字段缺失或包含未知字段")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def version(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){1,2}", value),
        "版本号不兼容",
    )
    return tuple(map(int, value.split("."))) + (0,) * (2 - value.count("."))


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "文件字段重复")
    return dict(pairs)


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: require(False))


def read(path, limit=MAX):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, "文件缺失、类型或大小不符")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) == info.st_size)
    return raw


def trusted(raw, pin):
    require(
        isinstance(pin, str) and re.fullmatch("[a-f0-9]{64}", pin) and sha(raw) == pin,
        "未提供独立可信的 SHA-256 或摘要不一致，已拒绝安装",
    )


def safe_name(name):
    path = PurePosixPath(name)
    require(
        name
        and str(path) == name
        and not path.is_absolute()
        and name.isprintable()
        and "\\" not in name
        and ":" not in name
        and not any(
            part in (".", "..", ".git", ".venv", ".tools")
            or (part.startswith(".") and part != ".gitignore")
            for part in path.parts
        ),
        "文件名或路径不安全",
    )


def unpack(raw):
    require(len(raw) <= MAX)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        records = z.infolist()
        require(0 < len(records) <= 1024 and sum(i.file_size for i in records) <= MAX)
        files = {}
        seen = set()
        for record in records:
            name = record.filename
            safe_name(name)
            key = unicodedata.normalize("NFC", name).casefold()
            mode = record.external_attr >> 16
            require(
                key not in seen
                and record.orig_filename == name
                and not record.is_dir()
                and stat.S_IFMT(mode) in (0, stat.S_IFREG)
                and not record.flag_bits & 1
                and record.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and record.file_size <= MAX // 2,
                "压缩包有冲突、链接、超限或加密条目",
            )
            seen.add(key)
            files[name] = z.read(record)
    return files


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e30


def model(raw, pin, *, offer=None, sample=None):
    trusted(raw, pin)
    files = unpack(raw)
    require(set(files) == MODEL_FILES | {"manifest.json"}, "ProvMO 只允许五个约定的 JSON 文件")
    for key in ("model.json", "evaluation.json", "manifest.json"):
        require(len(files[key]) <= 1024 * 1024)
    meta = decode(files["manifest.json"])
    require(
        meta["product"] == "AutoSali"
        and meta["schema"] == "autosali.offline.probability.v1"
        and meta["scope"] == "offline_history_only"
        and meta["name"] == "ProvMO"
        and meta["algorithm"] == "pooled_binary_logistic_l2"
        and meta["part"] == "holdout24",
        "仅兼容 AutoSali 离线概率模型 v1",
    )
    require(version(meta["version"]) >= version("0.1"))
    if offer is not None:
        require(
            offer["version"] == meta["version"]
            and offer["digest"] == pin
            and offer["bytes"] == len(raw)
            and offer["manifestSha256"] == sha(files["manifest.json"])
            and offer["modelSha256"] == sha(files["model.json"]),
            "ProvMO 版本、清单或权重与发布索引不一致",
        )
    if version(meta["version"]) == version("0.1"):
        require(pin == PIN, "冻结的 ProvMO 0.1 不接受同名替换")
    c = meta["compatible"]
    require(
        c["format"] == "json"
        and c["adapter"] == "research-only"
        and version(c["min_reader"]) <= READER < version(c["before_reader"])
        and version(c["min_python"]) <= sys.version_info[:3]
        and meta["dependencies"] == ["Python standard library"],
        "读取器、用途或依赖不兼容",
    )
    require(set(meta["files"]) == MODEL_FILES)
    for name, info in meta["files"].items():
        require(
            info["bytes"] == len(files[name]) and info["sha256"] == sha(files[name]),
            "模型内部文件摘要不符",
        )
    m = decode(files["model.json"])
    evaluation = decode(files["evaluation.json"])
    require(
        m["purpose"] == meta["scope"]
        and m["name"] == "ProvMO"
        and m["version"] == meta["version"]
        and m["kind"] == meta["algorithm"]
    )
    features = meta["features"]
    require(features == m["features"] == FEATURES, "特征顺序或算法不兼容")
    for key in ("weights", "center", "scale"):
        require(len(m[key]) == len(features) and all(numeric(x) for x in m[key]))
    require(
        min(m["scale"]) > 0 and numeric(m["intercept"]) and numeric(m["clip"]) and m["clip"] > 0
    )
    fit = m["fit"]
    require(
        type(fit["steps"]) is int
        and 0 < fit["steps"] < 10**9
        and type(fit["penalize_intercept"]) is bool
    )
    require(
        all(
            numeric(fit[k])
            for k in ("base_rate", "initial_log_loss", "final_log_loss", "step_size", "l2")
        )
    )
    require(fit["initial"] == "zero" and 0 <= fit["base_rate"] <= 1)
    for when in [
        meta["frozen_at_utc"],
        *([fit["trained_at_utc"]] if fit.get("trained_at_utc") is not None else []),
    ]:
        require(
            isinstance(when, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z", when)
        )
    lineage = meta["lineage"]
    for field in ("source_commit", "training_commit", "evaluation_commit"):
        require(re.fullmatch("[0-9a-f]{40}", lineage[field]))
    for field in (
        "snapshot_sha256",
        "training_inputs_sha256",
        "training_targets_sha256",
        "sources_sha256",
    ):
        require(re.fullmatch("[0-9a-f]{64}", lineage[field]))
    require(
        type(fit["rows"]) is type(fit["positives"]) is int
        and 0 <= fit["positives"] <= fit["rows"] == meta["evaluation"]["fit24"]["usable"]
        and abs(fit["base_rate"] * fit["rows"] - fit["positives"]) < 1e-6
        and fit["first"] < fit["stop"]
        and fit["x_sha256"] == meta["lineage"]["training_inputs_sha256"]
        and fit["y_sha256"] == meta["lineage"]["training_targets_sha256"]
    )
    require(
        lineage["repository"] == ("provestx/autookx" if pin == PIN else "provestx/ProvMO")
        and meta["lineage"]["source"] == "OKX public 1H history-candles"
    )
    signature = meta["signature"]
    require(
        signature["input"]
        == ["symbol", "t_utc_ms", "status", "25 positive hourly close prices from t-26h to t-2h"]
        and signature["labels"] == ["symbol", "t_utc_ms", "status", "open at t", "close at t+23h"]
        and signature["label"] == "price at t+24h strictly above opening at t"
        and signature["output"]["probability_up_24h"] == "float in [0,1] or null"
        and m["output"] == "probability_up_24h"
        and m["target"] == "close[t+23h] > open[t]"
        and m["input"] == "25 positive consecutive hourly closes t-26h to t-2h"
    )
    require(set(meta["evaluation"]) == {"fit24", "validation24", "holdout24", "forward26"})
    for part in meta["evaluation"].values():
        require(all(type(part[k]) is int for k in ("usable", "planned")))
        require(0 < part["usable"] <= part["planned"] <= 10**8)
        require(
            isinstance(part["from_utc"], str)
            and isinstance(part["until_utc"], str)
            and part["from_utc"] < part["until_utc"]
        )
        for key in ("auc", "brier", "reference_brier", "error_rate"):
            require(numeric(part[key]) and 0 <= part[key] <= 1)
    held = meta["evaluation"][meta["part"]]
    require(
        evaluation["part"] == meta["part"]
        and evaluation["eligible"] == held["usable"]
        and evaluation["planned"] == held["planned"]
        and evaluation["training_rate"]["brier"] == held["reference_brier"]
    )
    require(all(evaluation["candidate"][k] == held[k] for k in ("auc", "brier", "error_rate")))
    require(
        all(numeric(x["brier_diff"]) for x in evaluation["blocks"])
        and sum(x["n"] for x in evaluation["blocks"]) == held["usable"]
    )
    require(sum(x["n"] for x in evaluation["calibration"]) == held["usable"])
    for score in (evaluation["candidate"], evaluation["training_rate"]):
        require(
            type(score["error_count"]) is int
            and 0 <= score["error_count"] <= score["n"] == held["usable"]
        )
        require(all(numeric(score[k]) for k in ("log_loss", "auc", "brier", "error_rate")))
    require(
        all(
            type(evaluation[k]) is int and 0 <= evaluation[k] <= held["usable"]
            for k in ("positive", "ties")
        )
    )
    require(numeric(evaluation["omit_block_min"]) and numeric(evaluation["omit_block_max"]))
    for index, item in enumerate(evaluation["calibration"]):
        require(item["bin"] == index and type(item["n"]) is int and item["n"] >= 0)
        for key in ("mean", "frequency"):
            require(
                (item[key] is None and item["n"] == 0)
                or (numeric(item[key]) and 0 <= item[key] <= 1)
            )
    for index, item in enumerate(evaluation["blocks"]):
        require(item["index"] == index and type(item["n"]) is int and item["n"] > 0)
    x, y = (decode(files[f"{k}.json"]) for k in ("inputs", "targets"))
    require(
        x["part"] == y["part"] == meta["part"]
        and len(x["rows"]) == len(y["rows"]) == held["planned"]
    )
    first, stop = (
        int(datetime.fromisoformat(held[key]).timestamp()) * 1000
        for key in ("from_utc", "until_utc")
    )
    day = 86_400_000
    require(all(held[key].endswith("T00:00:00Z") for key in ("from_utc", "until_utc")))
    require(x["first"] == y["first"] == first and x["stop"] == y["stop"] == stop)
    times = {}
    for a, b in zip(x["rows"], y["rows"], strict=True):
        require(isinstance(a, list) and isinstance(b, list) and a[:2] == b[:2])
        symbol, stamp = a[:2]
        require(
            re.fullmatch(r"[A-Z0-9]{1,32}-USDT-SWAP", symbol)
            and type(stamp) is type(b[1]) is int
            and stamp == times.get(symbol, first - day) + day
            and stamp < stop,
            "历史样本时间或标识不符",
        )
        times[symbol] = stamp
        for row, count, allowed in (
            (a, 28, {"ok", "warmup", "insufficient_train", "feature_gap"}),
            (b, 5, {"ok", "no_label_volume", "label_gap"}),
        ):
            require(
                row[2] in allowed
                and len(row) == (count if row[2] == "ok" else 3)
                and all(numeric(v) and v > 0 for v in row[3:])
            )
        require(a[2] != "ok" or stamp - 26 * 3600000 >= x["start"])
    require(all(t + day == stop for t in times.values()))
    evidence = replay(m, x["rows"], y["rows"], held, sample)
    return {
        "manifest": meta,
        "replay": evidence,
        "model": m,
        "evaluation": evaluation,
        "size": len(raw),
        "digest": pin,
    }, files


def manifest(entries):
    return "".join(f"{sha(data)}  {name}\n" for name, data in sorted(entries.items())).encode()


def software(raw, pin, current):
    trusted(raw, pin)
    archive = unpack(raw)
    top = {name.split("/")[0] for name in archive}
    require(len(top) == 1)
    prefix = top.pop()
    files = {name.removeprefix(prefix + "/"): data for name, data in archive.items()}
    sums = files.pop("SHA256SUMS")
    require(sums == manifest(files), "软件内部文件清单不符")
    require(
        {
            "start.command",
            "api.command",
            "update.command",
            "uv.lock",
            "scripts/mac.sh",
            "src/autosali/local.py",
            "macos/Package.swift",
        }
        <= files.keys()
    )
    spec = tomllib.loads(files["pyproject.toml"].decode())
    name = spec["project"]["version"]
    info = plistlib.loads(files["macos/Scripts/Info.plist"])
    require(
        prefix == "AutoSali-" + name
        and spec["project"]["name"] == "autosali"
        and info["CFBundleShortVersionString"] == name
        and info["CFBundleIdentifier"] == "local.autosali.manager"
        and info["CFBundleExecutable"] == "AutoSali"
    )
    require(
        len(name.split(".")) == 3 and version(name) > version(current), "已有相同或更高的软件版本"
    )
    require(
        spec["tool"]["autosali"] == {"storage": 1, "postgres": 16, "control": 1}
        and info["LSMinimumSystemVersion"] == "14.0",
        "系统版本、数据库或管理协议不兼容",
    )
    require(re.fullmatch(rb"[0-9a-f]{40}\n", files["SOURCE_COMMIT.txt"]))
    require(
        {Path(k).name: sha(v) for k, v in files.items() if k.startswith("src/autosali/sql/")}
        == sql_hashes(),
        "本次更新改变数据库结构，须另行迁移",
    )
    return name, {**files, "SHA256SUMS": sums}


def sql_hashes():
    return {
        p.name: sha(p.read_bytes()) for p in Path(__file__).parents[1].joinpath("sql").glob("*.sql")
    }
