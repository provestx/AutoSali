"""官方历史日包。按目录 dateTs 校验 UTC+8 文件边界，数据内部仍使用 UTC 毫秒。"""

import json
import os
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import httpx

from autosali.collector import DownloadReader, Pacer
from autosali.market import DAY, HOUR
from autosali.okx.wire import Endpoint, Reader, Rejected, objects, single, timestamp

MODULES = {"2": ("candlesticks", "candlesticks"), "3": ("fundingrates", "swaprates")}
MAX_ZIP = 64 * 1024 * 1024
MAX_CSV = 256 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Daily:
    module: str
    start: int
    filename: str
    url: str

    def __post_init__(self):
        if self.module not in MODULES or (self.start + 8 * HOUR) % DAY:
            raise Rejected("归档模块或日界无效")
        date = datetime.fromtimestamp((self.start + 8 * HOUR) // 1000, UTC)
        kind, folder = MODULES[self.module]
        name = f"allswap-{kind}-{date:%Y-%m-%d}.zip"
        url = urlsplit(self.url)
        if (
            name != self.filename
            or url.scheme != "https"
            or url.netloc != "static.okx.com"
            or url.path != f"/cdn/okex/traderecords/{folder}/daily/{date:%Y%m%d}/{name}"
            or url.fragment
            or (url.query and not re.fullmatch("v=[0-9]+", url.query))
        ):
            raise Rejected("历史文件地址或文件名异常")


def inventory(reader: Reader, start: int, end: int) -> list[Daily]:
    if start >= end or (start + 8 * HOUR) % DAY or (end + 8 * HOUR) % DAY:
        raise Rejected("归档范围须按 UTC+8 日界对齐")
    entries = []
    for module in MODULES:
        for begin in range(start, end, 9 * DAY):
            finish = min(end, begin + 9 * DAY)
            result = single(
                reader.get(
                    Endpoint.ARCHIVE,
                    module=module,
                    instType="SWAP",
                    instFamilyList="ANY",
                    dateAggrType="daily",
                    begin=str(begin),
                    end=str(finish - 1),
                )
            )
            if result.get("dateAggrType") != "daily":
                raise Rejected("归档频率不符")
            for group in objects(result.get("details")):
                if group.get("instType") != "SWAP":
                    raise Rejected("历史产品类型不符")
                for row in objects(group.get("groupDetails")):
                    t = timestamp(row.get("dateTs"))
                    if not begin <= t < finish:
                        raise Rejected("归档日界越界")
                    entries.append(Daily(module, t, row["filename"], row["url"]))
    if len({item.filename for item in entries}) != len(entries):
        raise Rejected("归档日期重复")
    return sorted(entries, key=lambda d: (d.start, d.module))


def validate(path: Path, daily: Daily) -> str:
    if path.stat().st_size > MAX_ZIP:
        raise Rejected("归档文件超过限制")
    with zipfile.ZipFile(path) as z:
        files = z.infolist()
        if (
            len(files) != 1
            or files[0].filename != daily.filename[:-4] + ".csv"
            or not 0 < files[0].file_size <= MAX_CSV
            or z.testzip() is not None
        ):
            raise Rejected("归档清单或完整性异常")
    return sha256(path.read_bytes()).hexdigest()


def fetch(client: httpx.Client, folder: Path, daily: Daily) -> dict:
    target = folder / daily.filename
    if not target.is_file():
        for attempt in range(3):
            try:
                with (
                    NamedTemporaryFile(dir=folder, delete=False) as tmp,
                    client.stream("GET", daily.url, follow_redirects=False) as response,
                ):
                    response.raise_for_status()
                    for chunk in response.iter_bytes():
                        if tmp.tell() + len(chunk) > MAX_ZIP:
                            raise Rejected("文件过大")
                        tmp.write(chunk)
                validate(Path(tmp.name), daily)
                os.replace(tmp.name, target)
                break
            except (httpx.TransportError, zipfile.BadZipFile):
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
            finally:
                if "tmp" in locals():
                    Path(tmp.name).unlink(missing_ok=True)
    return {**asdict(daily), "digest": validate(target, daily), "bytes": target.stat().st_size}


def download(folder: Path, start: int, end: int, *, progress=None) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=90) as http:
        index = inventory(DownloadReader(http, Pacer()), start, end)
    with httpx.Client(timeout=120) as static:

        def one(item):
            try:
                result = fetch(static, folder, item)
            except (httpx.HTTPError, Rejected, zipfile.BadZipFile) as exc:
                result = {**asdict(item), "error": type(exc).__name__}
            if progress:
                progress(result)
            return result

        with ThreadPoolExecutor(max_workers=4) as pool:
            files = list(pool.map(one, index))
    names = {(r["module"], r["start"]) for r in files if "digest" in r}
    missing = [(m, t) for t in range(start, end, DAY) for m in MODULES if (m, t) not in names]
    result = {"start": start, "end": end, "files": files, "missing": missing}
    temporary = folder / "manifest.tmp"
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(folder / "manifest.json")
    return result
