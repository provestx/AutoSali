"""Deterministic vector figures read directly from sealed CSV outputs."""

import csv
from collections import Counter
from html import escape

from common import ROOT, cohort, dump
from summary import load

FONT = "Noto Sans CJK SC, PingFang SC, Microsoft YaHei, Arial, sans-serif"
INK = "#142D41"
GRAY = "#486377"
BLUE = "#1868A4"
TEAL = "#00786B"
RUST = "#B45421"
PHASES = ("validation", "holdout")
LABELS = ("验证期", "保留期")


class SVG:
    def __init__(self, w, h, title):
        self.lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img">',
            f"<title>{escape(title)}</title>",
            f'<rect width="{w}" height="{h}" fill="#F8FBFD"/>',
            f'<g font-family="{FONT}">',
        ]

    def text(self, x, y, t, size=16, colour=INK, bold=False, anchor="start"):
        self.lines.append(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{colour}" font-weight="{600 if bold else 400}" text-anchor="{anchor}">{escape(str(t))}</text>'
        )

    def rect(self, x, y, w, h, colour, r=2):
        self.lines.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{colour}"/>'
        )

    def line(self, x, y, u, v, col, width=1):
        self.lines.append(
            f'<path d="M{x} {y}L{u} {v}" stroke="{col}" stroke-width="{width}" stroke-linecap="round"/>'
        )

    def save(self, path):
        dump(path, ("\n".join(self.lines + ["</g>", "</svg>"]) + "\n").encode())


def coverage(folder):
    title = "保留期 720 个窗口中，126 个完成配对且有成交"
    canvas = SVG(1140, 914, title)
    canvas.text(34, 45, title, 26, INK, True)
    canvas.text(
        34,
        78,
        "每格代表一个合约的五天。按样本前成交额排序，所有 30 个席位保留在图中。",
        16,
        GRAY,
    )
    colours = [TEAL, "#C8DCEB", "#E39858", "#6C617D"]
    names = ["可比且至少一方有成交", "可比但都无成交", "至少一方未平仓", "训练资料不足"]
    for x, name, c in zip([35, 313, 547, 786], names, colours):
        canvas.rect(x, 104, 15, 15, c)
        canvas.text(x + 23, 117, name, 15)
    symbols = cohort()
    for i, sym in enumerate(symbols):
        canvas.text(35, 203 + i * 22, sym.removesuffix("-USDT-SWAP"), 13, INK, True)
    for p, phase in enumerate(PHASES):
        data = load(ROOT / "results" / phase / "windows.csv")
        x0 = 153 + p * 482
        stats = Counter()
        period = ("2025-12-25 至 2026-04-24", "2026-04-26 至 2026-08-24")[p]
        canvas.text(x0, 154, LABELS[p], 18, INK, True)
        canvas.text(x0 + 74, 154, period, 14, GRAY)
        for j in range(24):
            canvas.text(x0 + j * 19 + 8, 179, j + 1, 11, GRAY, anchor="middle")
        for i, sym in enumerate(symbols):
            for j in range(24):
                a, b = (data["base", m][sym, j] for m in ("sign", "median"))
                if a["status"] == "insufficient_train":
                    state = 3
                elif a["status"] != "ok" or b["status"] != "ok":
                    state = 2
                else:
                    state = 0 if a["fills"] or b["fills"] else 1
                stats[state] += 1
                canvas.rect(x0 + j * 19, 189 + i * 22, 16, 18, colours[state], 2)
        for j, lab in enumerate(["有成交", "无成交", "未平仓", "缺资料"]):
            x = x0 + j * 112
            canvas.rect(x, 868, 12, 12, colours[j])
            canvas.text(x + 17, 880, f"{lab} {stats[j]}", 14, INK, True)
    canvas.save(folder / "windows.svg")


def effects(folder):
    title = "延迟一小时后，保留期的平均差值转负"
    canvas = SVG(1140, 647, title)
    canvas.text(34, 46, title, 26, INK, True)
    canvas.text(
        34,
        78,
        "净收益差为中位数法减方向法，单位为基点。点为平均差值，横线为按时间分块重采样的 95% 区间。",
        16,
        GRAY,
    )
    for x, label, c in [(36, LABELS[0], BLUE), (174, LABELS[1], RUST)]:
        canvas.line(x, 111, x + 22, 111, c, 3)
        canvas.rect(x + 7, 107, 8, 8, c, 4)
        canvas.text(x + 32, 116, label, 15)
    canvas.text(885, 117, "验证期", 16, BLUE, True, anchor="middle")
    canvas.text(1030, 117, "保留期", 16, RUST, True, anchor="middle")

    def xx(bp):
        return round(435 + bp * 103, 2)

    for tick in (-2, -1, 0, 1, 2, 3):
        x = xx(tick)
        canvas.line(
            x, 138, x, 557, GRAY if tick == 0 else "#D5E2E9", 1.5 if not tick else 1
        )
        canvas.text(x, 579, str(tick), 14, GRAY, anchor="middle")
    names = [
        "基础成本",
        "手续费翻倍",
        "滑点翻倍",
        "两项翻倍",
        "两项三倍",
        "资金费全为支出",
        "额外延迟一小时",
    ]
    for i, n in enumerate(names):
        canvas.text(35, 174 + i * 60, n, 16, INK, i in (0, 6))
        canvas.line(34, 198 + i * 60, 1094, 198 + i * 60, "#E0E8F0")
    for p, phase in enumerate(PHASES):
        with (ROOT / "results" / phase / "paired.csv").open() as f:
            rows = list(csv.DictReader(f))
        assert [r["scenario"] for r in rows] == [
            "base",
            "fee2",
            "slip2",
            "both2",
            "both3",
            "fund_debit",
            "delay",
        ]
        for i, r in enumerate(rows):
            y = 160 + i * 60 + p * 17
            c = [BLUE, RUST][p]
            lo, d, hi = [
                float(r[key]) * 100 for key in ("p025_pp", "diff_pp", "p975_pp")
            ]
            canvas.line(xx(lo), y, xx(hi), y, c, 2.5)
            for mark in (lo, hi):
                canvas.line(xx(mark), y - 4, xx(mark), y + 4, c, 1.7)
            canvas.rect(xx(d) - 5, y - 5, 10, 10, c, 5)
            canvas.text(885 + p * 145, 174 + i * 60, f"{d:+.2f}", 17, c, True, "middle")
    canvas.text(
        34,
        618,
        "差值为正时，中位数法可能只是亏得更少。每种情景只纳入双方都完成平仓的窗口，延迟情景的样本会变化。",
        15,
        GRAY,
    )
    canvas.save(folder / "difference.svg")


def build(folder):
    coverage(folder)
    effects(folder)


if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    from run import compare

    (ROOT / "local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "local") as tmp:
        build(Path(tmp))
        compare(ROOT / "figures", Path(tmp))
    print("PASS: figures reproduced")
