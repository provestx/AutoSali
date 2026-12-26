"""安全入口。命令行不接受凭证和服务器地址，错误只输出已脱敏提示。"""

import argparse
import asyncio
import json
import sys
from decimal import DecimalException
from pathlib import Path

import httpx
import psycopg
from websockets.exceptions import WebSocketException

from autosali.settings import setting

from .collector import archive
from .feed import watch
from .okx.account import preflight
from .okx.products import catalog
from .okx.reconcile import reconcile
from .okx.wire import (
    DemoKeys,
    Endpoint,
    Reader,
    Rejected,
    check_environment,
    check_symbol,
    single,
    timestamp,
)
from .store import database
from .survey import survey

HELP = """AutoSali 只读工具与离线研究
  autosali observe                      自动巡检公开名单、订阅并生成小时评分
  autosali drill                        在独立数据库账本演练多空发单与恢复
  autosali manage [--account]            本机管理，显式选项读取模拟专户
  autosali guard [--once] [--market] [--deliver]  独立观察，只有显式 --deliver 才投递邮件
  autosali heartbeat [--seconds 20]       独立检查管理服务心跳并记录告警
  autosali audit [--account] [--seconds 30]  汇总只读证据并记录未解决项
  autosali replay                        执行多空离线故障回放
  autosali study train|holdout [--quick]   前段比较或使用冻结配置检查保留期
  autosali history --start 毫秒 --end 毫秒   下载官方全市场日包，按 UTC+8 日界左闭右开
  autosali prepare                       校验并生成独立列式研究缓存
  autosali survey [--account]            公开合约、下架线索、七日成交额与五档盘口巡检
  autosali probe                         公开时间与合约初筛
  autosali preflight                     核对模拟专户与逐仓合约
  autosali reconcile [--begin 毫秒]      订阅私有推送后核对快照，默认回查 1 小时
  autosali init-db                       应用数据库迁移
  autosali watch 合约... [--seconds 30] [--lookback 72]
                                        读取标记价、五档盘口、1H 与 5m，0 秒表示持续观察
  autosali archive 合约... [--days 7] [--bar 1H|5m|all] [--mark] [--end 毫秒]
                                        只补缺口，--all 代替合约代码可采集公开初筛全表
  所有网络命令锁定 OKX 全球站模拟环境，均无下单能力。详见 README.md。
"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected("命令或参数无效，请运行 autosali --help")


def parse(argv: list[str]):
    parser = Parser(add_help=False, allow_abbrev=False)
    subs = parser.add_subparsers(dest="cmd", required=True)

    def command(name: str):
        return subs.add_parser(name, add_help=False, allow_abbrev=False)

    for name in ("probe", "preflight", "init-db"):
        command(name)
    command("replay")
    command("observe")
    command("drill")
    audit = command("audit")
    audit.add_argument("--account", action="store_true")
    audit.add_argument("--seconds", type=int, default=30)
    for name in ("manage", "survey"):
        command(name).add_argument("--account", action="store_true")
    guard = command("guard")
    guard.add_argument("--once", action="store_true")
    guard.add_argument("--market", action="store_true")
    guard.add_argument("--deliver", action="store_true")
    guard.add_argument("--seconds", type=int, default=30)
    command("heartbeat").add_argument("--seconds", type=int, default=20)
    command("prepare")
    study = command("study")
    study.add_argument("stage", choices=("train", "holdout"))
    study.add_argument("--quick", action="store_true")
    history = command("history")
    history.add_argument("--start", required=True, type=int)
    history.add_argument("--end", required=True, type=int)
    command("reconcile").add_argument("--begin", type=int)
    observe = command("watch")
    observe.add_argument("symbols", nargs="+")
    observe.add_argument("--seconds", type=int, default=30)
    observe.add_argument("--lookback", type=int, default=72)
    collect = command("archive")
    collect.add_argument("symbols", nargs="*")
    collect.add_argument("--all", action="store_true")
    collect.add_argument("--days", type=int, default=7)
    collect.add_argument("--end", type=int)
    collect.add_argument("--bar", choices=("1H", "5m", "all"), default="1H")
    collect.add_argument("--mark", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "archive" and bool(args.symbols) == args.all:
        raise Rejected("请明确选择合约或指定 --all")
    for symbol in getattr(args, "symbols", []):
        check_symbol(symbol)
    return args


def probe(client: httpx.Client) -> dict:
    reader = Reader(client)
    now = timestamp(single(reader.get(Endpoint.TIME)).get("ts"))
    accepted = catalog(reader.get(Endpoint.PUBLIC, instType="SWAP"), now)
    return {
        "服务器时间毫秒": now,
        "公开合约初筛数": len(accepted.products),
        "账户验证": "未执行",
        "下单": "禁止",
    }


def dsn(*, research: bool = False) -> str:
    name = "AUTOSALI_RESEARCH_DSN" if research else "AUTOSALI_DSN"
    value = setting(name)
    if not value:
        raise Rejected("请设置专用数据库连接 " + name)
    if research and value == setting("AUTOSALI_DSN"):
        raise Rejected("请为研究配置独立数据库")
    return value


def show(data: dict):
    print(json.dumps(data, ensure_ascii=False, allow_nan=False), flush=True)


def execute(args, keys: DemoKeys | None) -> int:
    root = Path(setting("AUTOSALI_ARCHIVE", "data/history"))
    if args.cmd == "audit":
        from .checklist import audit

        result = audit(dsn(), keys=keys, seconds=args.seconds)
        show(result)
        return int(bool(result["未解决"]))
    if args.cmd == "guard":
        from .guard import guard

        return guard(
            dsn(),
            once=args.once,
            market=args.market,
            deliver=args.deliver,
            seconds=args.seconds,
            show=show,
        )
    if args.cmd == "observe":
        from .observer import observe

        asyncio.run(observe(dsn()))
        return 0
    if args.cmd == "drill":
        from .control.drill import rehearse

        with database() as db:
            show(rehearse(db))
        return 0
    if args.cmd == "manage":
        from .control.server import serve

        asyncio.run(
            serve(dsn(), root, Path(setting("AUTOSALI_REPORTS", "reports/study")), keys=keys)
        )
        return 0
    if args.cmd == "heartbeat":
        from .control.practice import SCOPE
        from .okx.wire import now_ms
        from .ops import observe

        with database() as conn:
            status = observe(conn, SCOPE, now_ms(), args.seconds * 1000)
            show({"管理服务": status})
            return int(status != "已收到心跳")
    if args.cmd == "replay":
        from .ledger.replay import report

        show(report())
        return 0
    if args.cmd == "history":
        from .research.files import download

        result = download(root, args.start, args.end)
        show({"日包数量": len(result["files"]), "缺失项": result["missing"]})
        return int(bool(result["missing"]))
    if args.cmd == "study":
        try:
            from .research.suite import encode, holdout, train
        except ImportError as exc:
            raise Rejected("研究功能需安装 research 可选依赖") from exc
        out = Path(setting("AUTOSALI_REPORTS", "reports/study"))
        if args.stage == "train":
            result = train(
                root, out, extended=not args.quick, progress=lambda status: show({"进度": status})
            )
        else:
            result = holdout(root, out)
        print(
            encode(
                {"试验": result["用途"], "组数": len(result["九组连续"]), "自动启用": False}
            ).decode()
        )
        return 0
    if args.cmd == "prepare":
        try:
            from .research.prepare import prepare
        except ImportError as exc:
            raise Rejected("研究功能需安装 research 可选依赖") from exc
        show(prepare(root))
        return 0
    if args.cmd == "survey":
        show(survey(dsn(), keys=keys))
        return 0
    if args.cmd == "init-db":
        with database() as conn:
            show(
                {
                    "已应用迁移": [
                        r[0] for r in conn.execute("SELECT name FROM revisions ORDER BY name")
                    ]
                }
            )
        return 0
    if args.cmd == "watch":
        report = asyncio.run(watch(dsn(), tuple(args.symbols), args.seconds, args.lookback))
        show(report)
        return int(report["行情检查"] != "已收到全部频道")
    if args.cmd == "archive":
        bars = ("1H", "5m") if args.bar == "all" else (args.bar,)
        kinds = ("trade", "mark") if args.mark else ("trade",)
        specs = [(bar, kind) for bar in bars for kind in kinds]
        results = archive(
            dsn(research=True), args.symbols, args.days, specs, end=args.end, progress=show
        )
        return int(
            any(
                row["资金费状态"] != "已读取"
                or any(item["outcome"] != "完整" for item in row["行情"])
                for row in results
            )
        )
    with httpx.Client(timeout=10) as client:
        if args.cmd == "preflight":
            result = preflight(Reader(client, keys)).summary()
            show(result)
            return int(result["存在持仓或挂单待核对"])
        if args.cmd == "reconcile":
            result = asyncio.run(reconcile(Reader(client, keys), args.begin))
            show(result)
            return int(result["待核实"])
        if args.cmd == "probe":
            show(probe(client))
            return 0
    raise Rejected("命令未实现")


def main() -> int:
    argv = sys.argv[1:]
    if not argv or argv in (["--help"], ["-h"]):
        print(HELP)
        return 0 if argv else 2
    try:
        check_environment()
        args = parse(argv)
        keys = (
            DemoKeys.from_env()
            if args.cmd in ("preflight", "reconcile") or getattr(args, "account", False)
            else None
        )
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        return execute(args, keys)
    except Rejected as exc:
        print(f"检查未通过（{exc}）", file=sys.stderr)
    except (
        httpx.HTTPError,
        WebSocketException,
        psycopg.Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        DecimalException,
    ) as exc:
        print(f"执行失败（{type(exc).__name__}），请检查配置、网络、数据库及响应", file=sys.stderr)
    except KeyboardInterrupt:
        print("用户已停止", file=sys.stderr)
        return 130
    return 1
