"""Optional UI regression. Uses a local Chromium and Playwright, never a web service."""

import argparse
import csv
import io
import json
import math
import shutil
from collections import Counter
from pathlib import Path

from core import (
    EVAL,
    PARTS,
    ROOT,
    TESTS,
    filehash,
    json_file,
    read_json,
    records,
    require,
)
from dashboard import ACTIONS, HOURLY


def exercise(page, screenshots=None):
    exports = {}
    errors, requests = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "console", lambda m: errors.append(m.text[:150]) if m.type == "error" else None
    )
    page.on(
        "request",
        lambda r: (
            requests.append(r.url[:100]) if not r.url.startswith("blob:") else None
        ),
    )
    page.set_default_timeout(7500)
    # Use a self-contained document in an offline context. Does not test OS file associations.
    page.set_content(
        (ROOT / "ledger.html").read_text(encoding="utf-8"),
        wait_until="load",
        timeout=60000,
    )
    ui = page.locator

    def export(key, count):
        with page.expect_download() as pending:
            ui("#" + key).click()
        download = pending.value
        require(
            download.suggested_filename.startswith("AutoSali-R03-"), "wrong CSV name"
        )
        rows = list(
            csv.DictReader(io.StringIO(download.path().read_text(encoding="utf-8-sig")))
        )
        require(len(rows) == count, (key, len(rows), count))
        exports[download.suggested_filename] = count
        return rows

    def tab(name):
        ui("[data-tab=" + name + "]").click()
        require(ui("nav [aria-pressed=true]").get_attribute("data-tab") == name, name)

    def part(value):
        ui("#split").select_option(value)
        require(ui("#split").input_value() == value, ("phase", value))

    def cells(n):
        require(ui("#matrix button:enabled").count() == n, ("visible windows", n))
        require(
            ui("#window-export").is_enabled() == (n > 0), "inconsistent export state"
        )

    require(ui("#split").input_value() == "holdout02", "unexpected default")
    cells(720)
    ui("#info").click()
    require(
        ui("#notes").is_visible() and "5 bp" in ui("#notes-body").inner_text(), "costs"
    )
    ui("#close-info").click()
    ui('[data-filter="active"]').click()
    cells(126)
    active = export("window-export", 126)
    require(
        Counter(r["reason"] for r in active) == {"both": 120, "sign": 6},
        "active breakdown",
    )
    ui("#reason").select_option("方向法单方成交")
    cells(6)
    ui("#clear").click()
    ui("#symbol").fill("bTc")
    cells(24)
    ui("#matrix button:enabled").first.click()
    page.keyboard.press("ArrowRight")
    require(
        ui(".cell[aria-pressed=true]").get_attribute("data-id") == "BTC-USDT-SWAP@1",
        "keyboard",
    )
    ui("#symbol").fill("nonexistent")
    cells(0)
    ui("#clear").click()
    ui("[data-filter=idle]").click()
    cells(326)
    ui("#reason").select_option("入场容量不足")
    cells(302)
    ui("#reason").select_option("不足一整张")
    cells(24)
    ui("[data-filter=blocked]").click()
    cells(196)
    require(ui("#hour").input_value() == "119", "last hour")
    ui("#prev-hour").click()
    require("119 / 120" in ui("#hour-n").inner_text(), "previous hour")
    ui("#next-hour").click()
    require(ui("#next-hour").is_disabled(), "slider end")
    ui("#hour").press("Home")
    require(ui("#prev-hour").is_disabled(), "slider start")
    data_id = ui(".cell[aria-pressed=true]").get_attribute("data-id")
    symbol, window = data_id.split("@")
    event_csv = export("hour-export", 240)
    selected = [
        r
        for r in records(ROOT / "results/holdout02/hours.csv.gz")
        if r["symbol"] == symbol and r["window"] == window
    ]
    for ref, row in zip(selected, event_csv, strict=True):
        require(
            ref["action"] in ACTIONS and ref["method"] == row["method"], "method order"
        )
        for field in HOURLY:
            require(
                math.isclose(float(ref[field]), float(row[field]), rel_tol=1e-9),
                (data_id, field),
            )
    ui("[data-filter=training]").click()
    cells(72)
    ui("#go-data").click()
    require(ui("#split").input_value() == "fit02", "coverage link")
    ui("#missing-only").check()
    require(ui("#quality-body tr").count() == 3, "R02 incomplete training")
    ui('[data-symbol="PNUT-USDT-SWAP"] button').click()
    require("8,544" in ui("#coverage-detail").inner_text(), "missing archived days")
    gaps = list(records(ROOT / "prepared/gaps.csv"))
    pn = [r for r in gaps if r["part"] == "fit02" and r["symbol"] == "PNUT-USDT-SWAP"]
    export("gaps-csv", len(pn))
    export("coverage-csv", 3)
    for phase in PARTS:
        part(phase)
        require(ui("#quality-body tr").count() == 30, ("coverage", phase))
    tab("model")
    require("47.942%" in ui("#ml-detail").inner_text(), "BTC frozen candidate")
    rows = export("model-csv", 3000)
    require(sum(x["probability_up_24h"] != "" for x in rows) == 2800, "unscored slots")
    weights = export("coeff-export", 7)
    model = read_json(ROOT / "models/ProvMO-0.1.json")
    require(
        [float(x["coefficient"]) for x in weights]
        == [*model["weights"], model["intercept"]],
        "coefficient precision",
    )
    ui("#ml-symbol").select_option("MATIC")
    require("不输出预测" in ui("#ml-detail").inner_text(), "gap prediction")
    samples = {}
    for phase in ("fit24", *TESTS):
        ui("[data-modelpart=" + phase + "]").click()
        count = ui("#ml-date option").count()
        require(
            count * 30
            == read_json(ROOT / f"mac_lab/registry/ProvMO-0.1/{phase}.metrics.json")[
                "planned"
            ],
            "daily positions",
        )
        ui("#ml-date").select_option(str(count - 1))
        require(ui(".bigprob").count() == 1, ("last prediction", phase))
        samples[phase] = count
    tab("carry")
    for phase in TESTS:
        part(phase)
        rows = list(records(ROOT / "results" / phase / "waits.csv"))
        require(ui("#wait-table tr").count() == len(rows), "wait count")
        if phase == "forward26":
            ui("#wait-open").check()
            outstanding = export("wait-export", 19)
            require(
                Counter(r["method"] for r in outstanding) == {"sign": 10, "median": 9},
                "unresolved",
            )
            ui("#wait-method").select_option("median")
            require(ui("#wait-table tr").count() == 9, "median outstanding")
    tab("windows")
    for phase in EVAL:
        part(phase)
        cells(30 * len(PARTS[phase].windows))
    widths = (1440, 1024, 768, 390, 320)
    for width in widths:
        page.set_viewport_size({"width": width, "height": 960})
        for name, phase in (
            ("windows", "holdout02"),
            ("model", "holdout24"),
            ("coverage", "fit02"),
            ("carry", "holdout24"),
        ):
            tab(name)
            part(phase)
            actual = page.evaluate("document.documentElement.scrollWidth")
            require(actual <= width + 1, (name, width, actual))
            if screenshots and width in (1440, 390):
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path=screenshots / f"{name}-{width}.png")
    require(not errors and not requests, ("UI issues", errors, requests))
    return {
        "html_sha256": filehash(ROOT / "ledger.html"),
        "screens": 4,
        "widths": widths,
        "injection": "offline document via page.set_content, no file URL navigation",
        "external_requests": len(requests),
        "javascript_errors": len(errors),
        "model_days": samples,
        "coverage_parts": len(PARTS),
        "window_parts": len(EVAL),
        "wait_parts": len(TESTS),
        "export_rows": exports,
        "hour_values_checked": len(HOURLY) * len(selected),
    }


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", default=shutil.which("chromium"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.browser, headless=True)
        try:
            page = browser.new_page(
                viewport={"width": 1320, "height": 950}, offline=True
            )
            report = exercise(page, args.screenshots)
            report["chromium"] = browser.version
            if args.output:
                json_file(args.output, report)
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
