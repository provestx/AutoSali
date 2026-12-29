"""在仓外准备组件发布物，输出待写入 GitHub 签名提交的摘要行，不签名或推送。"""

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from autosali.strategies.contract import encode
from autosali.updates import components as protocol
from autosali.updates.payload import decode, read, require, sha


def build(kind, packages, destination, previous=None):
    require(not os.path.lexists(destination), "仅写入新的输出目录")
    old = None
    payloads = {}
    entries = []
    if previous:
        require(not previous.is_symlink(), "拒绝链接目录")
        raw = read(previous / "catalog.json", protocol.LIMIT)
        old = decode(raw)
        require(encode(old) == raw)
        for digest, entry in protocol.catalog(old, kind).items():
            payloads[digest] = read(previous / (digest + ".json"), entry["bytes"])
            protocol.verify(payloads[digest], entry, kind)
            entries.append(entry)
    for path in packages:
        raw = read(path, protocol.MAX_PACKAGE[kind])
        obj = decode(raw)
        manifest = obj if kind == "strategy" else obj["manifest"]
        digest = sha(raw)
        entry = {"manifest": manifest, "digest": digest, "bytes": len(raw)}
        protocol.verify(raw, entry, kind)
        entries.append(entry)
        payloads[digest] = raw
    index = {
        "schema": protocol.INDEX,
        "kind": kind,
        "entries": entries,
        "revision": old["revision"] + 1 if old else 1,
    }
    protocol.advance(old, index, kind)
    raw = encode(index)
    with TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / "release"
        stage.mkdir(mode=0o700)
        for digest, data in payloads.items():
            (stage / (digest + ".json")).write_bytes(data)
        (stage / "catalog.json").write_bytes(raw)
        stage.rename(destination)
    return f"{protocol.LABEL[kind]}: {sha(raw)}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=protocol.ROOT)
    parser.add_argument("destination", type=Path)
    parser.add_argument("packages", type=Path, nargs="+")
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    print("目标目录", protocol.ROOT[args.kind])
    print(build(args.kind, args.packages, args.destination, args.previous))


if __name__ == "__main__":
    main()
