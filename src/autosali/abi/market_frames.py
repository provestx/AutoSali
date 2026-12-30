"""匿名行情的有界逐帧传递。读端仅依赖标准库和既有纯数据校验，兼容 -IBS。"""

from dataclasses import dataclass

from autosali.updates.payload import decode, require, sha, trusted

from .contracts import symbols
from .market_input import BATCH, GRID, MarketInput, encode

MAX_FRAME = 2 * 1024**2
MAX_BATCH = 128 * 1024**2


@dataclass(frozen=True, slots=True)
class FrameSet:
    header: bytes
    frames: tuple[bytes, ...]

    @property
    def digest(self):
        return sha(self.header)

    @property
    def size(self):
        return len(self.header) + sum(map(len, self.frames)) + 1 + len(self.frames)

    def write(self, stream):
        require(self.size <= MAX_BATCH, "全池输入超出预算")
        for frame in (self.header, *self.frames):
            require(0 < len(frame) <= MAX_FRAME, "分帧长度异常")
            require(stream.write(frame + b"\n") == len(frame) + 1, "未完整写入行情帧")

    def records(self, *, expected_sha256, universe):
        return records(
            self,
            expected_sha256=expected_sha256,
            target_ms=universe.target_ms,
            universe_sha256=universe.digest,
            plan=universe.plan,
        )


def read_frames(stream, *, expected_sha256):
    """独立通道一次只传一个时格。末帧不完整、总量超限、尾部夹带均拒绝。"""

    def line():
        raw = stream.readline(MAX_FRAME + 2)
        require(1 < len(raw) <= MAX_FRAME + 1 and raw.endswith(b"\n"), "空帧、帧超长或不完整")
        return raw[:-1]

    head = line()
    trusted(head, expected_sha256)
    pins = decode(head)["frames_sha256"]
    require(type(pins) is list and 1 <= len(pins) <= 1024, "帧索引异常")
    total = len(head) + 1
    bodies = []
    for pin in pins:
        record = line()
        total += len(record) + 1
        require(total <= MAX_BATCH, "全池输入超出预算")
        trusted(record, pin)
        bodies.append(record)
    require(stream.read(1) == b"", "全池输入含额外数据")
    return FrameSet(head, tuple(bodies))


def records(batch, *, expected_sha256, plan, target_ms, universe_sha256):
    """宿主独立传入预期摘要。先验全批，禁止用部分成功的帧计算截面。"""
    require(type(plan) is MarketInput and GRID.accepts(target_ms), "模型输入或目标错误")
    require(
        type(batch) is FrameSet
        and type(batch.header) is bytes
        and len(batch.header) <= MAX_FRAME
        and type(batch.frames) is tuple
        and 1 <= len(batch.frames) <= 1024
        and all(type(b) is bytes and 0 < len(b) <= MAX_FRAME for b in batch.frames)
        and batch.size <= MAX_BATCH,
        "行情帧不完整或超限",
    )
    trusted(batch.header, expected_sha256)
    header = decode(batch.header)
    proof = header["universe"]
    trusted(encode(proof), universe_sha256)
    names = symbols(tuple(m[0] for m in proof["members"]))
    require(
        header["schema"] == BATCH
        and header["universe_sha256"] == universe_sha256
        and header["model_sha256"] == plan.model_sha256
        and header["input_sha256"] == plan.digest
        and encode(header["market_input"]) == encode(plan.declaration())
        and proof["target_ms"] == target_ms
        and tuple(sorted(names)) == names
        and len(names) == len(batch.frames)
        and header["frames_sha256"] == [sha(frame) for frame in batch.frames],
        "批次、模型、清单、时格或完整性不符",
    )
    for name, frame in zip(names, batch.frames, strict=True):
        row = decode(frame)
        require(
            row["symbol"] == name
            and len(row["minutes"]) == plan.minutes
            and set(row["funding"]) == {source for source, _ in plan.funding},
            "分币帧与清单不一致",
        )
        yield row
