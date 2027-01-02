"""宿主算子与数据发行分离。仅用户显式安装时取固定版本，模型没有指定代码的权限。"""

import os
import stat
import sys
from importlib.abc import SourceLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import ModuleType

from autosali.settings import Rejected
from autosali.strategies.contract import encode, semver
from autosali.updates.model_source import API, RAW
from autosali.updates.payload import decode, read, require, sha, trusted

from . import demo_flow, flow_source

# 固定的独立宿主实现。更新数据、权重或策略不能改变路径、模块集合、加载顺序或源码摘要。
_IMPLEMENTATION = "bae23c9f102bbf208c3b1cb408ef5dec91de228e"
_ROOT = "/contents/research/fifteen_minute/decision_c/"
_ORDER = ("portable54", "marks54", "kernel57")
_PIN = sha(encode(demo_flow.OPERATORS))
_PACKAGE = "_autosali_host_" + _PIN
_LOCK = RLock()
_LIMIT = 256 * 1024


def directory():
    return Path.home() / "Library/Application Support/AutoSali/Operators" / _PIN


def _private(folder):
    s = folder.lstat()
    require(
        stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
        "配对算子目录须归当前用户独占，未改动已有目录",
    )


def _read(folder):
    _private(folder)
    require(
        {p.name for p in folder.iterdir()} == demo_flow.OPERATORS.keys(),
        "配对算子目录不完整或含额外文件",
    )
    contents = {}
    for name, pin in demo_flow.OPERATORS.items():
        raw = read(folder / name, _LIMIT)
        trusted(raw, pin)
        contents[name] = raw
    return contents


class _Local(SourceLoader):
    """只使用刚刚通过宿主固定摘要的内存字节。不按搜索路径导入，不接受 pyc。"""

    def __init__(self, name, data):
        self.path = str(directory() / (name + ".py"))
        self.data = data

    def get_data(self, path):
        require(path == self.path)
        return self.data

    def get_filename(self, fullname):
        return self.path


def kernel():
    with _LOCK:
        contents = _read(directory())
        if _PACKAGE in sys.modules:
            result = sys.modules[_PACKAGE].kernel57
        else:
            pkg = ModuleType(_PACKAGE)
            pkg.__path__ = []
            sys.modules[_PACKAGE] = pkg
            loaded = [_PACKAGE]
            try:
                for name in _ORDER:
                    key = _PACKAGE + "." + name
                    require(key not in sys.modules)
                    loader = _Local(name, contents[name + ".py"])
                    module = module_from_spec(spec_from_loader(key, loader))
                    sys.modules[key] = module
                    loaded.append(key)
                    loader.exec_module(module)
                    setattr(pkg, name, module)
                result = pkg.kernel57
            except BaseException:
                for key in loaded:
                    sys.modules.pop(key, None)
                raise
        demo_flow.operators(result)
        return result


def _stage(client):
    folder = directory()
    folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    _private(folder.parent)
    if folder.is_symlink() or folder.exists():
        _read(folder)
        return
    require(client.identity() is True)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        for name, pin in demo_flow.OPERATORS.items():
            raw = client._read(API, _ROOT + name + "?ref=" + _IMPLEMENTATION, RAW, _LIMIT)
            trusted(raw, pin)
            path = Path(tmp) / name
            with path.open("xb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        _read(Path(tmp))
        try:
            os.rename(tmp, folder)
        except OSError:
            if not folder.exists():
                raise
            _read(folder)


def _store(origin, material, files, write):
    """按内容寻址并排保存。已存在的不同内容不被覆盖。"""
    folder = directory().parent.parent / "PairModels" / material.digest
    files = {pin + ".bin": data for pin, data in files.items()}
    files["manifest.json"] = origin.manifest
    files["strategy.json"] = encode(material.entries[3]["spec"])
    if not folder.exists() and not folder.is_symlink():
        if not write:
            return False
        folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(folder.parent)
        with TemporaryDirectory(dir=folder.parent) as tmp:
            for name, raw in files.items():
                with (Path(tmp) / name).open("xb") as f:
                    os.fchmod(f.fileno(), 0o600)
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
            origin.confirm()
            try:
                os.rename(tmp, folder)
            except OSError:
                if not folder.exists():
                    raise
    _private(folder)
    require({p.name for p in folder.iterdir()} == files.keys(), "ProvMO 文件不完整")
    for name, raw in files.items():
        trusted(read(folder / name, len(raw)), sha(raw))
    return True


def installed(*, version, manifest):
    """会话准备时重新核实正式清单、撤销和配套策略，离线缓存本身不构成授权。"""
    origin = flow_source.source(version)
    require(sha(origin.manifest) == manifest, "模型版本已变化")
    materials, present = _materials(origin, False)
    require(present, "请先安装 ProvMO 和运行组件")
    return materials


def _materials(origin, write, expected_commit=None, expected_manifest=None):
    files = {}

    def fetch(pin):
        files[pin] = origin.read(pin)
        return files[pin]

    materials = demo_flow.inspect(origin.manifest, fetch)
    if write:
        require(
            (expected_commit, expected_manifest)
            in ((None, None), (origin.commit, materials.digest)),
            "已核验的模型版本发生变化，请重新检查",
        )
        origin.confirm()
        _stage(origin._client)
    present = directory().exists() or directory().is_symlink()
    if present:
        kernel()
        present = _store(origin, materials, files, write)
    origin.confirm()
    return materials, present


def _installed_origin(mode, version):
    # 本机目录只是查找提示。旧版仍需通过当前签名目录、撤销、原件和算子校验。
    require(mode in ("selected", "before"), "不支持的模型查询")
    if mode == "selected":
        return flow_source.source(version)
    latest = flow_source.source()
    data = decode(latest.manifest)
    refs = {v: entry["manifestSha256"] for v, entry in data["history"].items()}
    refs[data["version"]] = sha(latest.manifest)
    root = directory().parent.parent / "PairModels"
    for name in sorted(refs, key=semver, reverse=True):
        if semver(name) >= semver(version):
            continue
        if not (root / refs[name]).is_dir():
            continue
        origin = latest if name == data["version"] else flow_source.source(name)
        require(sha(origin.manifest) == refs[name], "已核验的模型版本发生变化，请重新检查")
        return origin
    raise Rejected("没有可用的已安装版本")


def _inspect(install_operators, expected_commit=None, expected_manifest=None, *, lookup=None):
    try:
        origin = _installed_origin(*lookup) if lookup else flow_source.source()
        materials, present = _materials(
            origin, install_operators, expected_commit, expected_manifest
        )
        if lookup:
            require(present, "没有可用的已安装版本")
        strategy = materials.entries[3]
        return {
            "version": decode(origin.manifest)["version"],
            "commit": origin.commit,
            "strategy": strategy["id"] + " " + strategy["version"],
            "operators": present,
            "manifest": materials.digest,
        }
    except Rejected:
        raise
    except (OSError, TypeError, ValueError, ImportError, AttributeError, KeyError, RecursionError):
        raise Rejected("配对原件或本机算子不可用，原会话与选择未变") from None


def local_display(version):
    """只读取本机展示信息。没有签名提交，不能用作安装或会话授权。"""
    root = directory().parent.parent / "PairModels"
    missing = "没有可用的已安装版本"
    require(root.is_dir() and not root.is_symlink() and directory().is_dir(), missing)
    _private(directory())
    require(all((directory() / name).is_file() for name in demo_flow.OPERATORS), missing)
    rows = []
    for folder in root.iterdir():
        if len(folder.name) != 64:
            continue
        try:
            _private(folder)
            raw = read(folder / "manifest.json", _LIMIT)
            trusted(raw, folder.name)
            data = decode(raw)
            name = data["version"]
            if version and version != name:
                continue
            strategy = decode(read(folder / "strategy.json", _LIMIT))
            label = strategy["id"] + " " + strategy["version"]
            rows.append((semver(name), name, label, folder.name))
        except (Rejected, OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    require(rows, missing)
    rank, name, label, digest = max(rows)
    require(sum(row[0] == rank for row in rows) == 1, missing)
    return {
        "version": name,
        "strategy": label,
        "manifest": digest,
        "operators": True,
        "commit": "",
    }


def check(lookup=None):
    if lookup and lookup[0] == "local":
        return local_display(lookup[1])
    return _inspect(False, lookup=lookup)


def install(*, expected_commit=None, expected_manifest=None):
    return _inspect(True, expected_commit, expected_manifest)
