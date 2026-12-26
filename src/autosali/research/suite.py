"""冻结输入、先滚动试验后保留期。输出只能作为研究草稿，不能触发交易。"""

import gzip
import json
from dataclasses import asdict, replace
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path

from autosali.market import DAY, HOUR
from autosali.okx.notices import DELISTINGS
from autosali.okx.wire import Rejected

from .dataset import COHORT, Baseline, Tape, add_minutes, build, calculate
from .execution import Config
from .limits import GROUPS
from .prepare import index
from .run import Trial


def encode(obj) -> bytes:
    def fallback(value):
        if isinstance(value, D):
            return str(value)
        raise TypeError("未知报告类型")

    return json.dumps(
        obj,
        default=fallback,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def save(path: Path, obj):
    payload = encode(obj)
    if path.suffix == ".gz":
        payload = gzip.compress(payload, compresslevel=5, mtime=0)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)


def contract(root: Path) -> dict:
    manifest = index(root)
    directory = Path(__file__).parents[1]
    modules = [
        directory / "models.py",
        directory / "universe.py",
        directory / "strategy.py",
        directory / "market.py",
    ]
    modules.extend([directory / "okx" / "notices.py", directory / "okx" / "wire.py"])
    for sub in ("ledger", "risk", "research"):
        modules.extend(sorted((directory / sub).glob("*.py")))
    fingerprints = {
        p.relative_to(directory).as_posix(): sha256(p.read_bytes()).hexdigest() for p in modules
    }
    return {
        "版本": 1,
        "用途": "仅探索，未批准",
        "来源": sha256(encode(manifest)).hexdigest(),
        "归档指纹": {item["filename"]: item["digest"] for item in manifest["files"]},
        "列式缓存摘要": sha256(
            encode(
                {
                    p.name: sha256(p.read_bytes()).hexdigest()
                    for p in sorted((root / "parquet").glob("*.parquet"))
                }
            )
        ).hexdigest(),
        "代码": sha256(encode(fingerprints)).hexdigest(),
        "模块摘要": fingerprints,
        "研究范围": list(COHORT),
        "日界": "UTC+8",
        "起点": manifest["start"],
        "终点": manifest["end"],
        "保留期起点": manifest["start"]
        + ((manifest["end"] - manifest["start"]) // DAY * 4 // 5) * DAY,
        "名单": asdict(Baseline()),
        "已核实下架": [asdict(n) for n in DELISTINGS],
        "冻结九组": [asdict(Config(g)) for g in GROUPS],
        "限制": [
            "人工限定样本，时点账户资格和历史规格未还原",
            "滚动七日成交额代理，缺少全量历史盘口",
            "分钟成交价代理标记价，上一分钟成交量代理可参与深度",
            "面值和交易精度由早期成交记录估计，杠杆与强平仅演练",
            "不能证明真实保护连续性、滑点或平台成交",
        ],
    }


def variations() -> dict[str, Config]:
    base = Config("B2")
    variants = {"基线": base}
    for score in (70, 80):
        variants[f"评分{score}"] = replace(base, score=score)
    for window, penalty in ((72, 20), (168, 10), (168, 20)):
        variants[f"相关性{window}惩罚{penalty}"] = replace(base, length=window, penalty=penalty)
    for threshold in (".001", ".003", ".005"):
        variants[f"偏差{threshold}"] = replace(base, entry_cap=D(threshold))
    for count in (1, 2, 4):
        variants[f"加仓{count}次"] = replace(base, max_adds=count)
    for pct in (".05", ".15"):
        variants[f"分级{pct}"] = replace(base, severe=D(pct))
    for reserve in (".1", ".3"):
        variants[f"预留{reserve}"] = replace(base, reserve=D(reserve))
    for floor in (".005", ".02"):
        variants[f"缓冲{floor}"] = replace(base, buffer=D(floor))
    variants.update(
        {
            "提前型": replace(base, be_r=D(".5"), trail_r=D(1)),
            "延后型": replace(base, be_r=D("1.5"), trail_r=D(3)),
            "更宽初始止损": replace(base, normal_atr=D(2), backup_atr=D(3)),
            "更紧初始止损": replace(base, normal_atr=D(1), backup_atr=D(2)),
            "池外转弱一次": replace(base, weak_periods=1),
            "成本加倍": replace(
                base, fee=base.fee * 2, impact=base.impact * 2, market_impact=base.market_impact * 2
            ),
            "延迟放大": replace(base, delay=4),
            "流动性下降": replace(base, participation=D(".002")),
            "复合压力": replace(
                base,
                fee=D(".001"),
                delay=4,
                impact=D(".001"),
                market_impact=D(".005"),
                participation=D(".001"),
            ),
        }
    )
    return variants


def inputs(tape: Tape, start: int, end: int, folder: Path) -> str:
    raw = []
    for t in range(start, end, HOUR):
        scores = tape.scores[t]
        for s in tape.members[t]:
            row = scores.get(s)
            if row:
                raw.append({**asdict(row), "候选": row.signal(75)})
    save(folder / "评分及原始候选.json.gz", raw)
    save(
        folder / "币池.json.gz",
        {str(t): symbols for t, symbols in tape.members.items() if start <= t < end},
    )
    save(folder / "监测.json.gz", {str(t): x for t, x in tape.levels.items() if start <= t < end})
    save(folder / "观察精度.json", {s: asdict(i) for s, i in tape.instruments.items()})
    return sha256(encode(raw)).hexdigest()


def summarize(tape: Tape, config: Config, start: int, end: int, folder: Path) -> dict:
    result = Trial(tape, config).run(start, end)
    row = result.summary
    if row["最大持仓数"] > 5 or row["正常预算峰值"] > D(".025") or row["兜底预算峰值"] > D(".05"):
        raise Rejected("模拟账本违反硬性预算")
    curve = result.equity
    daily = [(a[0], b[1] / a[1] - 1) for a, b in zip(curve[::288], curve[288::288])]
    row["最差日"] = min(daily, key=lambda x: x[1]) if daily else None
    record = {
        "配置": asdict(config),
        "摘要": row,
        "委托与成交": result.orders,
        "信号决策": result.signals,
        "五分钟权益": curve,
        "熔断": result.events,
    }
    save(folder / (config.group + ".json.gz"), record)
    return row


def folds(
    tape: Tape, start: int, end: int, configs: dict[str, Config], folder: Path, *, days: int = 6
):
    results = {}
    for name, config in configs.items():
        results[name] = []
        for i, t in enumerate(range(start, end, days * DAY)):
            finish = min(end, t + days * DAY)
            if end - finish < days * DAY // 2:
                finish = end
            row = summarize(tape, config, t, finish, folder / name / f"窗口{i + 1}")
            results[name].append(row)
            if finish == end:
                break
    return results


def train(root: Path, output: Path, *, extended=True, progress=None) -> dict:
    plan = contract(root)
    if (output / "保留期.json").exists():
        raise Rejected("此目录已有保留期结果，禁止以同一保留期重新调参")
    tape = build(root, Baseline())
    start, end = tape.start + 31 * DAY, tape.training_end
    target = output / "前段"
    if progress:
        progress("预热完成，开始九组独立账本")
    raw_digest = inputs(tape, start, end, target)
    configs = {g: Config(g) for g in GROUPS}
    matrix = [summarize(tape, c, start, end, target / "连续") for c in configs.values()]
    rolling = folds(tape, start, end, configs, target / "分段")
    result = {
        "用途": "离线工程试验",
        "起点": start,
        "终点": end,
        "原始打分摘要": raw_digest,
        "九组连续": matrix,
        "独立窗口": rolling,
    }
    if extended:
        if progress:
            progress("九组完成，比较参数和压力情景")
        daily = folds(tape, start, end, configs, target / "独立日", days=1)
        for rows in daily.values():
            for row in rows:
                prices = tape.hourly["BTC-USDT-SWAP"]
                group = [prices[t] for t in range(row["起点"] + HOUR, row["终点"] + 1, HOUR)]
                change = group[-1].close / group[0].open - 1
                magnitude = (max(x.high for x in group) - min(x.low for x in group)) / group[0].open
                row["事后日型"] = (
                    "突发"
                    if magnitude >= D(".08")
                    else "上涨"
                    if change >= D(".03")
                    else "下跌"
                    if change <= D("-.03")
                    else "震荡"
                )
        result["独立日"] = daily
        result["单项比较"] = folds(tape, start, end, variations(), target / "变体")
        result["名单比较"] = {}
        for hours, confirm in ((6, 1), (6, 2), (24, 2), (168, 1), (168, 2)):
            name = f"{hours}小时连续{confirm}期"
            if progress:
                progress("换池研究 " + name)
            calculate(tape, Baseline(hours, confirm))
            add_minutes(tape, root)
            inputs(tape, start, end, target / name)
            result["名单比较"][name] = folds(tape, start, end, {"B2": Config("B2")}, target / name)[
                "B2"
            ]
        if progress:
            progress("对照五分钟成交额至少为历史中位数两倍的离线情景")
        volume = build(root, Baseline(volume_multiple=D(2)))
        inputs(volume, start, end, target / "放量辅助")
        result["放量辅助"] = folds(volume, start, end, configs, target / "放量辅助")
    save(output / "前段.json", result)
    save(output / "冻结.json", plan)
    return result


def holdout(root: Path, output: Path) -> dict:
    plan = contract(root)
    if not (output / "冻结.json").is_file() or (output / "冻结.json").read_bytes() != encode(plan):
        raise Rejected("冻结配置、代码或数据清单不一致，拒绝读取保留期")
    if (output / "保留期.json").exists():
        return json.loads((output / "保留期.json").read_text())
    tape = build(root, Baseline(), include_holdout=True)
    start, end = tape.training_end, tape.end
    folder = output / "保留期"
    digest = inputs(tape, start, end, folder)
    matrix = [summarize(tape, Config(g), start, end, folder / "连续") for g in GROUPS]
    result = {
        "用途": "固定九组保留期诊断，禁止据此调参",
        "起点": start,
        "终点": end,
        "原始打分摘要": digest,
        "九组连续": matrix,
        "未选用参数": True,
    }
    save(output / "保留期.json", result)
    return result
