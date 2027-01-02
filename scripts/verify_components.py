"""用与应用相同的读取器离线核对组件目录。不会签名、授权、推送或启动交易。"""

import argparse
import json
import sys
from contextlib import contextmanager
from pathlib import Path

from autosali.settings import Rejected
from autosali.strategies.contract import MAX_INDEX, MAX_PACK, verify_content
from autosali.strategies.portfolio import PROFILES, directory
from autosali.updates import components as protocol
from autosali.updates.payload import decode, read, require, trusted

LEGACY = (
    (
        "AutoSali-Strategies-SHA256",
        "753ed96ef050a77ee6c55dc2017834144ddd6844b31285ed0d26e6f4c3943eaa",
    ),
    (
        "AutoSali-Strategies-V2-SHA256",
        "4daf18ce84cfbe38bfd9c1c0a4f861ff1b9452e955d1033745129f6472f2536d",
    ),
    (
        "AutoSali-Strategies-V3-SHA256",
        "5f8460c6daaf3ea7f46c3b900761807fb27b331b9347f66f6aacaba2b3cab73f",
    ),
    (
        "AutoSali-Strategies-V4-SHA256",
        "093b91d8f87270ef0b088ce27f08cec9deb9bdbdaeab1e027fbefd96ab69a30e",
    ),
)
EXAMPLES = {
    "954a193302ff51dfea747aa53b7ba86c8d7c49fdefab82583ebb0b372a2f915a",
    "3d06a717270b9eada9492b9fe6f5e00ca846e1c3a4d1eecd21e38a75fbbdddff",
    "6c7b7c6325e696774d81eeeebe0b556cc82d66ddfa46de71c6cb460670e9b4e9",
    "a62ad280ec75de01582e1bbd5fc07b3a5c59b556348cbe8156e918387705a197",
    "28b11c78b7386b11c8d56d674adee19bbb1ca44d5d061667a6577a927d47e038",
    "fd63a3ccfeecf414af7765942a479710477df63c3cc13ceb7fb6f5dc2df23ed8",
    "371e114d9382a9a7f89ac5d674b3aa5a8a568ae14958d422dea453933f8872ff",
}


class VerificationError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@contextmanager
def stage(code, explanation):
    try:
        yield
    except Rejected as error:
        raise VerificationError(code, f"{explanation}。{error}") from None
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        raise VerificationError(code, explanation) from None


def file_bytes(path, limit):
    require(not path.lstat().st_mode & 0o111, "只允许非可执行数据文件")
    return read(path, limit)


def checked_catalog(kind, root, digest):
    with stage("E_PATH", "请核对目录、文件类型和大小"):
        require(not root.is_symlink() and root.is_dir())
        raw = file_bytes(root / "catalog.json", protocol.LIMIT)
    with stage("E_TRUST", "目录摘要不符"):
        trusted(raw, digest)
    with stage("E_CATALOG", "目录结构或身份不符"):
        index = protocol.signed_index(raw, digest, kind)
        entries = protocol.catalog(index, kind)
        if kind == "strategy":
            reserved = {(r.id, r.version) for r in PROFILES.values()}
            require(
                all(
                    (x["manifest"]["id"], x["manifest"]["version"]) not in reserved
                    for x in entries.values()
                ),
                "占用已登记的历史策略身份",
            )
    with stage("E_PATH", "目录只能包含索引和列明的数据文件"):
        extra = (
            {"modules.json"} if kind == "strategy" and (root / "modules.json").exists() else set()
        )
        if extra and (root / "explore.json").exists():
            extra.add("explore.json")
        require(
            {p.name for p in root.iterdir()}
            == {"catalog.json", *(key + ".json" for key in entries)} | extra
        )
    for key, entry in entries.items():
        with stage("E_CAPABILITY", "读取协议或宿主能力不匹配"):
            protocol.validate(kind, entry["manifest"])
        with stage("E_PACKAGE", "包内容、摘要、维度或已知向量不符"):
            payload = file_bytes(root / (key + ".json"), entry["bytes"])
            protocol.verify(payload, entry, kind)
    if extra:
        from autosali.strategies.modules import validate_registry
        from autosali.updates.payload import sha

        with stage("E_MODULE", "独立模块目录未通过预检"):
            data = file_bytes(root / "modules.json", 524288)
            registry = validate_registry(data, sha(data), index)
            if "explore.json" in extra:
                from autosali.abi.explore import ADD, BASE, CONFIRMED, FIXED, SCHEMA, fixed_limits
                from autosali.strategies.contract import encode
                from autosali.strategies.explore_review import Review
                from autosali.strategies.inventory import InventoryRule
                from autosali.strategies.modules import BOUNDED, CONFIRM, _index
                from autosali.updates.payload import fields

                raw = file_bytes(root / "explore.json", 524288)
                doc = _index(raw, sha(raw), "explore.registry.v1")
                parents = {
                    sha(encode(r["module"])): r
                    for r in registry["entries"]
                    if r["module"]["engine"] == "directional.v1"
                }
                require(doc["entries"])
                for item in doc["entries"]:
                    parent = parents.get(item["parent"])
                    require(parent is not None)
                    fixed = BOUNDED in parent["module"]["requires"]
                    fields(
                        item,
                        "issuer",
                        "scope",
                        "schema",
                        "parent",
                        "first",
                        "until",
                        "operations",
                        "maxGrossBps",
                        "maxDeficitBps",
                        "maxAdds",
                        "review",
                        *(
                            ["existingIsolatedLeverage"]
                            if fixed and "existingIsolatedLeverage" in item
                            else []
                        ),
                        *([] if fixed else ["inventory"]),
                    )
                    require(
                        item["issuer"] == "strategy"
                        and item["scope"] == "okx-demo"
                        and item["schema"] == SCHEMA
                        and item["parent"] in parents
                    )
                    review = Review.parse(item["review"])
                    require(
                        all(
                            type(item[k]) is int
                            for k in ("maxGrossBps", "maxDeficitBps", "maxAdds", "first", "until")
                        )
                        and 0 < item["first"] < item["until"]
                        and 1 <= item["maxGrossBps"] <= 10000
                        and 0 <= item["maxDeficitBps"] <= 10000
                        and item["maxAdds"] in (0, 1, 2, 4)
                    )
                    if fixed:
                        require(
                            fixed_limits(
                                item.get("existingIsolatedLeverage", [1]),
                                parent["policy"]["targetBps"],
                                review,
                                item["maxGrossBps"],
                                item["maxDeficitBps"],
                            )
                            and item["maxAdds"] == 0
                            and item["operations"]
                            == (CONFIRMED if CONFIRM in parent["module"]["requires"] else FIXED)
                            and parent["policy"]["targetBps"]
                            <= min(item["maxGrossBps"], review.perSymbolBps)
                        )
                    else:
                        rule = InventoryRule.parse(item["inventory"])
                        require(
                            rule.maintainBps <= item["maxGrossBps"]
                            and item["operations"]
                            == sorted(BASE | ({ADD} if item["maxAdds"] else set()))
                        )
    return index


def check_legacy(root, message):
    require(
        root is not None and not root.is_symlink() and root.is_dir(),
        "须给出策略分支的 strategies 目录",
    )
    for number, (label, expected) in enumerate(LEGACY, 1):
        require(message.count(label) == 1 and f"{label}: {expected}" in message.splitlines())
        folder = root / f"v{number}"
        require(not folder.is_symlink())
        raw = file_bytes(folder / "manifest.json", MAX_INDEX)
        trusted(raw, expected)
        for rule in directory(decode(raw)).values():
            parent = folder / rule.id
            require(not parent.is_symlink())
            verify_content(file_bytes(parent / (rule.version + ".json"), MAX_PACK), rule)


def verify(args):
    kind = args.kind
    index = checked_catalog(kind, args.directory, args.sha256)
    with stage(
        "E_HISTORY", "首次发布从第 1 版开始。后续发布须给出上一签名目录与独立摘要并追加新条目"
    ):
        if args.initial:
            require(not args.previous_sha256 and index["revision"] == 1)
        else:
            require(args.previous_sha256 and args.previous is not None)
            old = checked_catalog(kind, args.previous, args.previous_sha256)
            if kind == "strategy" and args.sha256 == args.previous_sha256:
                # 只追加独立扩展时，参数目录及模块必须逐字节不变。
                require(args.message_file and (args.directory / "explore.json").is_file())
                require(
                    file_bytes(args.directory / "modules.json", 524288)
                    == file_bytes(args.previous / "modules.json", 524288)
                )
                prior = args.previous / "explore.json"
                require(
                    not prior.exists()
                    or file_bytes(args.directory / "explore.json", 524288)
                    != file_bytes(prior, 524288)
                )
            else:
                protocol.advance(old, index, kind)
                require(
                    index["revision"] == old["revision"] + 1
                    and len(index["entries"]) > len(old["entries"])
                )
    if args.message_file is not None:
        with stage("E_PIN", "提交正文必须唯一绑定当前目录摘要"):
            message = read(args.message_file, 131072).decode("utf-8")
            require(protocol.pin(message, kind) == args.sha256)
        with stage("E_EXAMPLE", "示例和测试条目不得提交到正式目录"):
            require(not any(row["digest"] in EXAMPLES for row in index["entries"]))
        if kind == "strategy":
            with stage("E_LEGACY", "历史策略的四行摘要、目录或源包不完整"):
                check_legacy(args.legacy_root, message)
            with stage("E_MODULE", "请核对独立模块摘要及追加历史"):
                from autosali.strategies.modules import STRATEGY
                from autosali.updates.payload import sha

                ext = args.directory / "explore.json"
                previous = args.previous / "explore.json" if args.previous else None
                label = "AutoSali-Explore-SHA256"
                if ext.exists():
                    current = file_bytes(ext, 524288)
                    require(
                        message.count(label) == 1
                        and f"{label}: {sha(current)}" in message.splitlines()
                    )
                    new = decode(current)
                    if previous and previous.exists():
                        before = file_bytes(previous, 524288)
                        old = decode(before)
                        require(
                            current == before
                            or (
                                new["revision"] == old["revision"] + 1
                                and new["entries"][: len(old["entries"])] == old["entries"]
                                and set(old["revoked"]) <= set(new["revoked"])
                            )
                        )
                    else:
                        require(new["revision"] == 1)
                else:
                    require(label not in message and not (previous and previous.exists()))
                path = args.directory / "modules.json"
                prior = args.previous / "modules.json" if args.previous else None
                if path.exists():
                    raw = file_bytes(path, 524288)
                    require(
                        message.count(STRATEGY) == 1
                        and f"{STRATEGY}: {sha(raw)}" in message.splitlines()
                    )
                    new = decode(raw)
                    if prior and prior.exists():
                        before = file_bytes(prior, 524288)
                        old = decode(before)
                        require(
                            raw == before
                            or (
                                new["revision"] == old["revision"] + 1
                                and new["entries"][: len(old["entries"])] == old["entries"]
                                and set(old["revoked"]) <= set(new["revoked"])
                            )
                        )
                    else:
                        require(new["revision"] == 1)
                else:
                    require(STRATEGY not in message and not (prior and prior.exists()))
    else:
        with stage("E_PIN", "核对旧版发布物需提供提交正文"):
            require(args.legacy_root is None)
    return {
        "ok": True,
        "code": "OK",
        "protocol": "1.2.0"
        if any(
            row["manifest"]["schema"] in {"autosali.intent.v1", "provmo.forecast.v1"}
            for row in index["entries"]
        )
        else protocol.OBSERVATION_PROTOCOL
        if kind == "model"
        else protocol.PROTOCOL,
        "kind": kind,
        "revision": index["revision"],
        "entries": len(index["entries"]),
        "digest": args.sha256,
        "messageChecked": args.message_file is not None,
        "githubSignatureChecked": False,
        "releaseApproved": False,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kind", choices=protocol.ROOT)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--sha256", required=True, help="核实的当前目录摘要")
    history = cli.add_mutually_exclusive_group(required=True)
    history.add_argument("--initial", action="store_true", help="仅用于该通道的第 1 版")
    history.add_argument("--previous", type=Path)
    cli.add_argument("--previous-sha256", help="独立取得的上一签名目录摘要")
    cli.add_argument(
        "--message-file", type=Path, help="发布前必须核对拟提交的正文，提交后再核对实际正文"
    )
    cli.add_argument(
        "--legacy-root", type=Path, help="策略正式预检须提供保留 v1 至 v4 的 strategies 目录"
    )
    args = cli.parse_args()
    try:
        result = verify(args)
    except VerificationError as exc:
        result = {"ok": False, "code": exc.code, "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
