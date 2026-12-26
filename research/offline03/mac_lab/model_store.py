"""AutoSali 离线研究模型库。仅 sync 子命令会请求指定的 GitHub 研究数据包。"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

if not __package__:
    # The trusted reader is installed next to this CLI. No imports from the model store.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ProvMO as pm
else:
    from . import ProvMO as pm

READER = (1, 0, 0)
APP = "AutoSali"
PIN = {"0.1": "c0ea6557c02bf0d3df59c063fa5b51e6088e4b23ef7f6cd6923c452339fbd8c6"}
REPOSITORY = "provestx/autookx"
BRANCH = "research/offline-okx-03"
FILES = {
    "manifest.json",
    "evaluation.json",
    "model.json",
    "inputs.json",
    "targets.json",
}
MAX_ZIP = 1_000_000
NUMBER = r"(?:0|[1-9][0-9]{0,3})"
VER = r"(" + NUMBER + r"\." + NUMBER + r"(?:\." + NUMBER + r")?)"
SHA = r"[0-9a-f]{64}"
COMMIT = r"[0-9a-f]{40}"
check = pm._check


def _pin(version, expected):
    check(type(version) is str and re.fullmatch(VER, version), "版本格式错误")
    check(
        expected is None or type(expected) is str and re.fullmatch(SHA, expected),
        "需提供可信 SHA-256",
    )
    pinned = PIN.get(version)
    if pinned is not None:
        check(expected is None or expected == pinned, "与内置的可信版本摘要不符")
        return pinned
    check(expected is not None, "新版本须显式指定经独立核实的 SHA-256")
    return expected


def _version(text):
    check(
        re.fullmatch(NUMBER + r"\." + NUMBER + r"\." + NUMBER, text), "接口版本格式无效"
    )
    return tuple(map(int, text.split(".")))


def _valid_time(text):
    parsed = dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    return int(parsed.replace(tzinfo=dt.timezone.utc).timestamp()) * 1000  # noqa: UP017


def _header(meta, version):
    check(
        set(meta)
        == {
            "schema",
            "product",
            "name",
            "version",
            "frozen_at_utc",
            "scope",
            "compatible",
            "algorithm",
            "features",
            "signature",
            "dependencies",
            "part",
            "evaluation",
            "lineage",
            "files",
        },
        "清单字段不符",
    )
    check(
        meta["schema"] == "autosali.offline.probability.v1"
        and meta["product"] == APP
        and meta["scope"] == "offline_history_only"
        and (meta["name"], meta["version"]) == ("ProvMO", version),
        "产品、版本或用途不兼容",
    )
    req = meta["compatible"]
    check(
        set(req) == {"min_reader", "before_reader", "min_python", "format", "adapter"}
        and req["adapter"] == "research-only"
        and req["format"] == "json"
        and _version(req["min_reader"]) <= READER < _version(req["before_reader"])
        and _version(req["min_python"] + ".0")[:2] <= sys.version_info[:2],
        "本地读取器不兼容",
    )
    check(
        meta["dependencies"] == ["Python standard library"]
        and meta["features"] == list(pm.FEATURES)
        and meta["algorithm"] == "pooled_binary_logistic_l2",
        "特征或依赖不兼容",
    )
    check(set(meta["files"]) == FILES - {"manifest.json"}, "文件清单不完整")
    line = meta["lineage"]
    check(
        line["repository"] == REPOSITORY
        and line["branch"] == BRANCH
        and line["api"] == "https://www.okx.com/api/v5/market/history-candles",
        "来源与固定仓库不符",
    )
    for name in ("training_commit", "source_commit", "evaluation_commit"):
        check(re.fullmatch(COMMIT, line[name]), "提交标识缺失")
    for name in (
        "training_inputs_sha256",
        "training_targets_sha256",
        "snapshot_sha256",
        "sources_sha256",
    ):
        check(re.fullmatch(SHA, line[name]), "训练快照标识缺失")
    check(
        meta["signature"]["input"]
        == [
            "symbol",
            "t_utc_ms",
            "status",
            "25 positive hourly close prices from t-26h to t-2h",
        ]
        and meta["signature"]["labels"]
        == ["symbol", "t_utc_ms", "status", "open at t", "close at t+23h"]
        and meta["signature"]["output"]
        == {
            "probability_up_24h": "float in [0,1] or null",
            "sample_id": "SYMBOL@YYYY-MM-DD",
            "status": "coverage code",
        },
        "输入或输出签名不兼容",
    )


def _semantics(meta, data):
    model = data["model.json"]
    check(
        set(model)
        == {
            "name",
            "version",
            "kind",
            "purpose",
            "input",
            "target",
            "output",
            "features",
            "center",
            "scale",
            "clip",
            "intercept",
            "weights",
            "fit",
        },
        "模型含未声明字段",
    )
    check(
        (
            model["name"],
            model["version"],
            model["kind"],
            model["purpose"],
            model["output"],
        )
        == (
            pm.NAME,
            meta["version"],
            meta["algorithm"],
            meta["scope"],
            "probability_up_24h",
        )
        and model["features"] == meta["features"]
        and model["clip"] == pm.CLIP
        and model["target"] == "close[t+23h] > open[t]"
        and model["input"] == "25 positive consecutive hourly closes t-26h to t-2h",
        "模型与清单不一致",
    )
    for field in ("weights", "scale", "center"):
        check(
            type(model[field]) is list
            and len(model[field]) == 6
            and all(
                type(v) in (int, float) and math.isfinite(v) and abs(v) < 1e8
                for v in model[field]
            ),
            "系数不合法",
        )
    check(
        min(model["scale"]) >= pm.EPS
        and type(model["intercept"]) in (int, float)
        and abs(model["intercept"]) < 1e8,
        "缩放或偏置不合法",
    )
    train = model["fit"]
    check(
        train["x_sha256"] == meta["lineage"]["training_inputs_sha256"]
        and train["y_sha256"] == meta["lineage"]["training_targets_sha256"]
        and 0 < train["positives"] < train["rows"]
        and train["base_rate"] == pm._q(train["positives"] / train["rows"]),
        "训练来源或统计不符",
    )
    part = meta["part"]
    check(
        re.fullmatch("[a-z][a-z0-9_]{1,31}", part) and part != train["split"],
        "独立检验集标识错误",
    )
    x, y = data["inputs.json"], data["targets.json"]
    pm._assert_panel(x, part, False, meta)
    pm._assert_panel(y, part, True, meta)
    check(
        train["first"] < train["stop"] <= x["start"]
        and x["stop"] <= _valid_time(meta["frozen_at_utc"])
        and x["start"] == y["start"],
        "训练或验证时间越界",
    )
    scores = pm._score(model, x, y)
    check(pm._equal(scores, data["evaluation.json"]), "独立检验分数无法复现")
    summary = meta["evaluation"][part]
    check(
        summary["usable"] == scores["eligible"]
        and all(
            pm._equal(summary[k], scores["candidate"][k])
            for k in ("brier", "error_rate", "auc")
        )
        and pm._equal(summary["reference_brier"], scores["training_rate"]["brier"]),
        "评估摘要不一致",
    )


def _inspect(raw, version, expected):
    pin = _pin(version, expected)
    check(
        type(raw) is bytes and 0 < len(raw) <= MAX_ZIP and pm._sha(raw) == pin,
        "研究包大小或 SHA-256 不符",
    )
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        check(
            not z.comment
            and len(z.infolist()) == len(FILES)
            and set(z.namelist()) == FILES,
            "拒绝额外、重复或缺失的文件",
        )
        for item in z.infolist():
            check(
                stat.S_ISREG(item.external_attr >> 16)
                and item.filename == item.orig_filename
                and item.compress_type == zipfile.ZIP_STORED
                and item.flag_bits == 0
                and item.file_size == item.compress_size
                and 0 < item.file_size <= MAX_ZIP
                and not item.extra
                and not item.comment,
                "仅支持普通 JSON 文件",
            )
        check(sum(f.file_size for f in z.infolist()) <= MAX_ZIP, "包过大")
        meta = pm._decode(z.read("manifest.json"))
        _header(meta, version)
        data = {}
        for name in sorted(FILES - {"manifest.json"}):
            spec = meta["files"][name]
            b = z.read(name)
            check(
                set(spec) == {"bytes", "sha256"}
                and len(b) == spec["bytes"]
                and pm._sha(b) == spec["sha256"],
                "文件校验失败",
            )
            data[name] = pm._decode(b)
    _semantics(meta, data)
    return meta, data


def _local(path):
    info = path.lstat()
    check(
        stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_ZIP,
        "非普通文件或大小越界",
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        check(stat.S_ISREG(st.st_mode) and st.st_size == info.st_size, "文件已变化")
        raw = f.read(MAX_ZIP + 1)
        check(len(raw) == info.st_size, "读取不完整")
    return raw


def _source(version, commit):
    check(
        type(commit) is str and re.fullmatch(COMMIT, commit),
        "必须使用完整的四十位提交号",
    )
    check(re.fullmatch(VER, version), "版本不合法")
    return "research/offline03/releases/ProvMO-" + version + ".zip"


def github_bytes(version, commit):
    """One authenticated GitHub Contents GET. Use only an existing local gh session."""
    path = _source(version, commit)
    trusted = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh", "/usr/bin/gh")
    gh = next((x for x in trusted if os.access(x, os.X_OK)), None)
    check(gh, "未找到 GitHub CLI。可用 import 导入已下载的校验包")
    uri = "repos/" + REPOSITORY + "/contents/" + path + "?ref=" + commit
    result = subprocess.run(
        [
            gh,
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "-H",
            "Accept: application/vnd.github+json",
            uri,
        ],
        cwd="/",
        check=False,
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        env={
            **os.environ,
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
            "GH_PAGER": "",
        },
    )
    check(
        result.returncode == 0 and len(result.stdout) <= 1_600_000,
        "指定文件不可用。请检查本机 GitHub 只读授权、提交和网络",
    )
    blob = json.loads(result.stdout)
    check(
        blob.get("type") == "file"
        and blob["path"] == path
        and blob["encoding"] == "base64"
        and type(blob["size"]) is int
        and 0 < blob["size"] <= MAX_ZIP,
        "GitHub 文件描述无效",
    )
    raw = base64.b64decode("".join(blob["content"].splitlines()), validate=True)
    check(len(raw) == blob["size"], "GitHub 响应截断")
    return raw


def default_directory():
    parent = Path.home() / (
        "Library/Application Support" if sys.platform == "darwin" else ".local/share"
    )
    return parent / APP / "ResearchModels"


class Store:
    """Private model storage with no active-version pointer or executable payloads."""

    def __init__(self, directory=None):
        self.directory = (
            Path(directory).absolute() if directory else default_directory()
        )

    def _folder(self, create=False):
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        state = self.directory.lstat()
        check(
            stat.S_ISDIR(state.st_mode)
            and state.st_uid == os.getuid()
            and not state.st_mode & 0o077,
            "模型库应是本人独占的普通目录，权限为 0700",
        )

    def _path(self, version):
        check(re.fullmatch(VER, version), "版本不合法")
        return self.directory / ("ProvMO-" + version + ".zip")

    def _save(self, raw, version, expected):
        pin = _pin(version, expected)
        meta, values = _inspect(raw, version, pin)
        self._folder(create=True)
        path = self._path(version)
        # A private temporary inode is fsynced and checked before an atomic hard link.
        # link() cannot overwrite any existing version, including in a concurrent race.
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".pending-") as tmp:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            check(pm._sha(_local(Path(tmp.name))) == pin, "落盘后重新校验失败")
            try:
                os.link(tmp.name, path, follow_symlinks=False)
                state = "imported"
            except FileExistsError:
                check(pm._sha(_local(path)) == pin, "同版本冲突，拒绝覆盖已有文件")
                state = "already_present"
        return {
            "name": meta["name"],
            "version": meta["version"],
            "state": state,
            "sha256": pin,
            "verified_rows": values["evaluation.json"]["eligible"],
            "activated": False,
        }

    def import_file(self, path, version, expected=None):
        _pin(version, expected)
        return self._save(_local(Path(path)), version, expected)

    def sync(self, version, commit, expected=None):
        _pin(version, expected)
        _source(version, commit)
        return self._save(github_bytes(version, commit), version, expected)

    def versions(self):
        if not self.directory.exists():
            return []
        self._folder()
        result = []
        for f in sorted(self.directory.iterdir()):
            m = re.fullmatch("ProvMO-" + VER + r"\.zip", f.name)
            if m and stat.S_ISREG(f.lstat().st_mode):
                # A listing describes files only. Loading always rechecks the trusted pin.
                result.append(
                    {"version": m[1], "bytes": f.lstat().st_size, "activated": False}
                )
        return result

    def _read(self, version, expected):
        _pin(version, expected)
        self._folder()
        return _inspect(_local(self._path(version)), version, expected)

    def verify(self, version, expected=None):
        meta, _ = self._read(version, expected)
        return {
            "name": meta["name"],
            "version": version,
            "sha256": _pin(version, expected),
            "model_sha256": meta["files"]["model.json"]["sha256"],
            "verified": True,
            "activated": False,
            "compatible": meta["compatible"],
            "part": meta["part"],
            "summary": meta["evaluation"][meta["part"]],
        }

    def evaluate(self, version, expected=None):
        meta, data = self._read(version, expected)
        return {
            "version": version,
            "scope": meta["scope"],
            "scores": data["evaluation.json"],
        }

    def predict(self, version, sample_id, expected=None):
        meta, data = self._read(version, expected)
        for r in data["inputs.json"]["rows"]:
            if sample_id == r[0] + "@" + pm._clock_iso(r[1])[:10]:
                return {
                    "name": pm.NAME,
                    "part": meta["part"],
                    "version": version,
                    "scope": meta["scope"],
                    "sample_id": sample_id,
                    "status": r[2],
                    "features_until_utc": pm._clock_iso(r[1] - pm.HOUR),
                    "target_start_utc": pm._clock_iso(r[1]),
                    "target_until_utc": pm._clock_iso(r[1] + pm.DAY),
                    "probability_up_24h": pm._predict_row(data["model.json"], r),
                }
        raise ValueError("只允许已登记的历史样本")


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, help="本人独占的本机模型目录")
    tasks = parser.add_subparsers(dest="task", required=True)
    tasks.add_parser("list", help="仅列出本地文件")
    for command in ("import", "sync", "verify", "predict", "evaluate"):
        task = tasks.add_parser(command)
        task.add_argument("--version", required=True, help="明确指定版本，例如 0.1")
        task.add_argument("--sha256", help="从可信渠道独立核对的研究包摘要")
        if command == "import":
            task.add_argument(
                "path", type=Path, help="已下载的指定数据包，可位于旧目录"
            )
        if command == "sync":
            task.add_argument("--commit", required=True, help="固定 GitHub 完整提交号")
        if command == "predict":
            task.add_argument("sample", help="已登记的历史样本")
    args = parser.parse_args()
    store = Store(args.store)
    try:
        if args.task == "import":
            result = store.import_file(args.path, args.version, args.sha256)
        elif args.task == "sync":
            result = store.sync(args.version, args.commit, args.sha256)
        elif args.task == "list":
            result = store.versions()
        elif args.task == "verify":
            result = store.verify(args.version, args.sha256)
        elif args.task == "predict":
            result = store.predict(args.version, args.sample, args.sha256)
        else:
            result = store.evaluate(args.version, args.sha256)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 0
    except (
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        zipfile.BadZipFile,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        RecursionError,
    ) as exc:
        print(
            "研究包校验或导入被拒绝。",
            str(exc) if type(exc) is ValueError else type(exc).__name__,
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(_main())
