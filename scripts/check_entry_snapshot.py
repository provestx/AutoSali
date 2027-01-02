"""只读核对一格本机公开行情原件。可选复算同币报价变化对冻结额度的影响。"""

import argparse
import json
import sqlite3
from contextlib import closing
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

from autosali.abi.forecast_group import REVIEW
from autosali.demo_experiment_risk import _limit
from autosali.risk.sizing import floor_lot
from autosali.updates.payload import decode, fields, read, require, trusted


def inspect(root, t):
    require(REVIEW.accepts(t), "需要 UTC 复评格")
    path = root / "anchors.sqlite"
    require(path.is_file() and not path.is_symlink(), "缺少观察锚")
    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute(
            "SELECT data,pin,forecast,state,state_pin FROM tape WHERE t=?", (t,)
        ).fetchone()
    require(row, "该格没有冻结记录")
    raw, pin, expected, state, state_pin = row
    trusted(raw, pin)
    stamp, receipt, q15, specs = decode(raw)
    require((stamp, receipt) == (t, expected) and q15.keys() == specs.keys(), "行情锚不匹配")
    if state is not None:
        trusted(state, state_pin)
        require(decode(state)["market"]["t"] * 60000 == t, "估值状态错格")
    paths = list((root / "receipts").glob(f"*.{t}.forecast.json"))
    require(len(paths) == 1, "未找到唯一预测原件")
    raw = read(paths[0], 8 * 1024**2)
    trusted(raw, receipt)
    data = decode(raw)
    require(data["targetMs"] == t and set(data["members"]) == set(specs), "预测名单不符")
    return specs, {
        "目标毫秒": t,
        "已核对合约": len(specs),
        "已核对估值": state is not None,
        "二次报价": "原观察锚未保存，不能据此判定未下单原因",
    }


def compare(specs, case):
    fields(case, "symbol", "side", "amount", "firstUnits", "secondMark", "secondEdge", "otherUnits")
    spec = specs[case["symbol"]]
    side = {"long": 1, "short": -1}[case["side"]]
    amount, units, mark, edge, other = (
        D(case[k]) for k in ("amount", "firstUnits", "secondMark", "secondEdge", "otherUnits")
    )
    tick, lot, minimum, face = (D(spec[k]) for k in ("tickSz", "lotSz", "minSz", "ctVal"))
    require(
        all(
            x.is_finite() and x > 0
            for x in (amount, units, mark, edge, other, tick, lot, minimum, face)
        )
    )
    with localcontext() as ctx:
        ctx.prec = 80
        require(not edge % tick and not units % lot)
        px = _limit(edge, side, tick)
        old = floor_lot(other, lot)
        proposed = floor_lot(min(other, units, amount / (face * max(mark, px))), lot)
        return {
            "原拟张数": str(old),
            "原拟金额超额": old * face * px > amount,
            "收紧后张数": str(proposed),
            "达到最小张数": proposed >= minimum,
            "范围": "仅复核容量，不含账户、风险、费用及委托结果",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="本机指定部署的观察目录")
    parser.add_argument("target", type=int)
    parser.add_argument("--case", type=Path, help="可选的单币脱敏报价 JSON")
    args = parser.parse_args()
    specs, report = inspect(args.archive, args.target)
    if args.case:
        report["输入情形"] = compare(specs, decode(read(args.case, 8192)))
    print(json.dumps(report, ensure_ascii=False))
