"""Optional public archive extraction for the independent post-replay audit."""

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import re
import subprocess
import tarfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode

from collect import CACHE, META, get
from common import API, DAY, ROOT, H, dump, js, ms, require, sha, utc
from micro import EVIDENCE, samples

STORE = ROOT / "local" / "depth"
BOOK_PREFIX = "https://static.okx.com/cdn/okx/match/orderbook/"

STAMP = re.compile(rb'"ts"\s*:\s*"?(\d+)')
SNAP = re.compile(rb'"action"\s*:\s*"snapshot"')


def catalog(sym, t, module):
    day = utc(t + 8 * H if module == 1 else t)[:10]
    url = (
        API
        + "public/market-data-history?"
        + urlencode(
            {
                "module": module,
                "instType": "SWAP",
                "instFamilyList": sym.removesuffix("-SWAP"),
                "dateAggrType": "daily",
                "begin": ms(day),
                "end": ms(day),
            }
        )
    )
    data = json.loads(get(url))["data"][0]["details"]
    if not data:
        return {"api": META[url], "item": None}
    items = data[0]["groupDetails"]
    require(len(items) == 1, (sym, t, module))
    item = items[0]
    require(
        item["filename"].startswith(sym + "-")
        and day in item["filename"]
        and item["url"].startswith("https://static.okx.com/cdn/"),
        item["filename"],
    )
    return {"api": META[url], "item": item}


def build_catalog(dest):
    result = {}
    for s, t in sorted({(r["symbol"], int(r["t"])) for r in samples()}):
        key = f"{s}@{t}"
        result[key] = {str(m): catalog(s, t, m) for m in [1, 4]}
        print(
            key,
            [x["item"]["sizeMB"] if x["item"] else None for x in result[key].values()],
            flush=True,
        )
    js(dest / "catalog.json", result)


def file_digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def retrieve(item):
    name = item["filename"]
    url = item["url"]
    require(Path(name).name == name and url.split("?")[0].endswith("/" + name), name)
    require(
        url.startswith(
            (BOOK_PREFIX, "https://static.okx.com/cdn/okex/traderecords/trades/daily/")
        ),
        name,
    )
    path = STORE / name
    side = STORE / (name + ".json")
    if (CACHE / sha(url.encode())).is_file():
        path = CACHE / sha(url.encode())
        side = path.with_suffix(".json")
    if not side.exists():
        manual = STORE / (name.split("-")[0] + ".json")
        if (
            path.exists()
            and manual.exists()
            and json.loads(manual.read_text())["url"] == url
        ):
            side = manual
        else:
            temp = path.with_suffix(".part")
            for attempt in range(3):
                res = subprocess.run(
                    [
                        "curl",
                        "-q",
                        "-fsS",
                        "--max-time",
                        "420",
                        "--max-filesize",
                        "950000000",
                        url,
                        "-o",
                        str(temp),
                    ],
                    capture_output=True,
                    check=False,
                )
                if res.returncode == 0:
                    temp.replace(path)
                    break
                if res.returncode in (63, 22):
                    break
                time.sleep(2**attempt)
            require(res.returncode == 0, str(res.stderr[:180]))
            js(
                side,
                {
                    "url": url,
                    "retrieved": dt.datetime.now(dt.UTC).isoformat(),
                    "sha256": file_digest(path),
                    "bytes": path.stat().st_size,
                },
            )
    meta = json.loads(side.read_text())
    require(meta["url"] == url and file_digest(path) == meta["sha256"], name)
    return path, meta


def prints(path, sym, t):
    data = []
    with zipfile.ZipFile(path) as z:
        require(len(z.namelist()) == 1, path.name)
        with z.open(z.namelist()[0]) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"))
            for r in reader:
                stamp = int(r["created_time"])
                if t <= stamp < t + 60000:
                    require(r["instrument_name"] == sym, "wrong symbol")
                    data.append([stamp, r["price"], r["size"], r["side"]])
    return sorted(data, key=lambda a: a[0])


def slice_book(path, t):
    state = []
    with tarfile.open(path, mode="r|gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            with tar.extractfile(member) as stream:
                for line in stream:
                    stamp = int(STAMP.search(line).group(1))
                    if stamp > t + 1000:
                        return state
                    if stamp < t - 1800000:
                        continue
                    if stamp <= t and SNAP.search(line):
                        state.clear()
                    state.append(line)
    return state


def extract(task):
    key, entries, out = task
    s, t = key.split("@")
    t = int(t)
    folder = out / key
    if (folder / "record.json").exists():
        return key, "cached"
    record = {}
    blocks = []
    for kind in ("1", "prior", "4"):
        if kind not in entries:
            continue
        item = entries[kind]["item"]
        if not item:
            record[kind] = {"missing": "no archive in catalog"}
            continue
        try:
            path, meta = retrieve(item)
            if kind == "1":
                record["prints"] = prints(path, s, t)
            else:
                blocks.extend(slice_book(path, t))
            record[kind] = meta
        except (
            ValueError,
            OSError,
            KeyError,
            tarfile.TarError,
            zipfile.BadZipFile,
        ) as ex:
            record[kind] = {"missing": str(ex)[:180]}
    payload = b"".join(blocks)
    record["decoded_sha256"] = sha(payload)
    record["messages"] = len(blocks)
    dump(folder / "depth.jsonl.gz", gzip.compress(payload, mtime=0))
    js(folder / "record.json", record)
    return key, {
        k: meta["missing"]
        for k, meta in record.items()
        if isinstance(meta, dict) and "missing" in meta
    } or len(blocks)


def build(out):
    STORE.mkdir(exist_ok=True, parents=True)
    base = json.loads((EVIDENCE / "slices/index.json").read_text())
    for key, entries in base.items():
        sym, t = key.split("@")
        if int(t) % DAY == 0 and "prior" not in entries:
            entries["prior"] = catalog(sym, int(t) - DAY, 4)
    js(out / "index.json", base)
    tasks = [(k, entries, out) for k, entries in base.items()]
    tasks.sort(key=lambda x: float((x[1]["4"]["item"] or {"sizeMB": "0"})["sizeMB"]))
    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(extract, tasks):
            print(*result, flush=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-only", action="store_true")
    opts = parser.parse_args()
    out = ROOT / "local" / "micro"
    if opts.catalog_only:
        build_catalog(out)
    else:
        build(out)
        for key in json.loads((EVIDENCE / "catalog.json").read_text()):
            for name in ("depth.jsonl.gz", "record.json"):
                a = out / key / name
                b = EVIDENCE / "slices" / key / name
                if name.endswith("gz"):
                    require(
                        gzip.decompress(a.read_bytes())
                        == gzip.decompress(b.read_bytes()),
                        key,
                    )
                else:
                    current = json.loads(a.read_text())
                    pinned = json.loads(b.read_text())
                    for source in (current, pinned):
                        for module in ("1", "4", "prior"):
                            if module in source:
                                source[module].pop("retrieved", None)
                    require(current == pinned, key)
        print("PASS: acquired slices match the pinned archive")
