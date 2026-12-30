"""模拟配对只读运行入口。信号和意图不能提交订单，保护端独立保留持仓。"""

from dataclasses import dataclass, replace
from time import monotonic_ns

from autosali.strategies.contract import encode
from autosali.strategies.pair_net import PairNet
from autosali.updates.payload import decode, require, sha, trusted

from . import local_risk, replay_window
from .demo_flow import INPUT, Materials, operators
from .forecast_group import REVIEW, ForecastReceipt, ForecastSpec
from .group_host import _group, history_pin
from .market_input import MINUTE
from .pair_cycle import Frame, priced
from .pair_inputs import supplement
from .pair_review import Journal, review


@dataclass(frozen=True)
class Forecast:
    selection: tuple
    target_ms: int
    input_sha256: str
    groups: tuple
    auxiliary: tuple
    auxiliary_sha256: str
    journal_pin: str
    risk: local_risk.Result
    next_state: bytes
    manifest_sha256: str

    @property
    def trading_authority(self):
        return False


def prepare(materials, journal, packet, *, expected_history, expected_keys):
    t = packet["target_ms"]
    plan = packet["plan"]
    require(
        type(materials) is Materials
        and materials.binding.valid(t)
        and plan.digest == INPUT["planSha256"]
        and plan.grid == REVIEW
        and plan.minutes == INPUT["minutes"]
        and max(plan.depths) * REVIEW.step // MINUTE == INPUT["priorMinutes"],
        "E_FLOW_WINDOW 行情输入或有效格不符",
    )
    require(
        type(journal) is Journal and not journal.pending and not journal.residual,
        "E_FLOW_PROTECT 在途委托或残仓优先保护",
    )
    require(
        history_pin(t, packet["expected_ids"], packet["prior_unavailable"], packet["calendars"])
        == expected_history,
        "E_FLOW_UNIVERSE 母集或结算日历不符",
    )
    result = replay_window.prepare(journal, **packet)
    window = result.window
    require(window is not None, result.reason)
    require(
        expected_keys == sha("".join(f"{t},{s}\n" for s in window.rank_ids).encode()),
        "E_FLOW_UNIVERSE 排名名单错位",
    )
    for name in window.rank_ids:
        require(
            tuple(sorted(row.value.funding_ms for row in packet["funding"][name]))
            == packet["calendars"][name].expected_ms,
            "E_FLOW_FUNDING 缺少结算或结算重复",
        )
    return window


def risk_key(materials, window):
    return sha(
        encode([materials.digest, materials.binding.digests, window.target_ms, window.digest])
    )


def _heads(materials, window, packet, kernel, clock, checked_ms, synthetic):
    binding = materials.binding
    _, model, weights, _ = materials.entries
    weight = weights["artifactSha256"]
    t = window.target_ms
    issued = packet["issued_ms"]
    require(
        binding.first <= issued <= checked_ms and issued + packet["uncertainty_ms"] < t,
        "E_FLOW_CLOCK 未到激活时间或收件倒置",
    )
    current = materials.members
    rows = kernel.compute(current, materials.first_replay_ms, window)
    require(len(rows) == len(window.rank_ids), "E_FLOW_UNIVERSE 输出名单不完整")
    spec = ForecastSpec(
        model_version=model["version"],
        model_sha256=model["artifactSha256"],
        weight_revision=f"{weights['version']}-r{weights['revision']}",
        weight_sha256=weight,
        first_target_ms=REVIEW.next(binding.first - 1),
        until_ms=min(binding.until, t + REVIEW.step),
        not_before_ms=binding.first,
        probability_source="stack.prob",
        mean_source="stack.mean",
        quantile_sources=("risk.lower", "normalized.median", "risk.upper"),
        source_scope=binding.scope,
    )
    now, u = local_risk._clock(clock, t)
    require(now >= checked_ms, "E_FLOW_CLOCK 校时倒退")
    groups = tuple(
        _group(
            row,
            ForecastReceipt(
                symbol=name,
                input_sha256=window.digest,
                target_ms=t,
                cutoff_ms=t - MINUTE,
                input_received_ms=packet["received_ms"],
                ready_ms=packet["ready_ms"],
                issued_ms=issued,
                received_ms=now,
                uncertainty_ms=max(u, packet["uncertainty_ms"]),
                synthetic=synthetic,
            ),
            spec,
        )
        for row, name in zip(rows, window.rank_ids, strict=True)
    )
    return rows, groups, now


def _observe(materials, packet, *, expected_history, expected_keys, kernel, clock):
    """独立采集四期预测供后续实收对照。无库存、交易策略、信号或意图。"""
    operators(kernel)
    began = monotonic_ns()
    window = prepare(
        materials, Journal(), packet, expected_history=expected_history, expected_keys=expected_keys
    )
    t = window.target_ms
    checked, margin = local_risk._clock(clock, t)
    rows, groups, _ = _heads(materials, window, packet, kernel, clock, checked, False)
    require(checked + margin + (monotonic_ns() - began + 999999) // 1000000 < t, "观察计算超时")
    return window, rows, groups


def observe(materials, packet, *, expected_history, expected_keys, kernel, clock):
    return _observe(
        materials,
        packet,
        expected_history=expected_history,
        expected_keys=expected_keys,
        kernel=kernel,
        clock=clock,
    )[2]


def forecast(
    materials,
    journal,
    packet,
    *,
    expected_history,
    expected_keys,
    kernel,
    prior,
    prior_pin,
    clock,
    receipts,
    synthetic,
):
    """调用方必须绑定宿主时钟、独立实收、固定算子以及上格状态。未决与超时不推进状态。"""
    operators(kernel)
    require(type(synthetic) is bool)
    trusted(prior, prior_pin)
    state = decode(prior)
    window = prepare(
        materials, journal, packet, expected_history=expected_history, expected_keys=expected_keys
    )
    return _evaluate(materials, journal, window, packet, kernel, clock, state, receipts, synthetic)


def _advance(materials, kernel, window, rows, state):
    t = window.target_ms
    _, _, weights, _ = materials.entries
    weight = weights["artifactSha256"]
    previous = state["market"]
    start = state["firstMs"]
    require(
        type(start) is int
        and REVIEW.accepts(start)
        and materials.first_replay_ms <= start <= t
        and previous["weight"] == weight
        and previous["t"] * MINUTE + REVIEW.step == t,
        "E_FLOW_STATE 估值状态跨组、漏格或重复消费",
    )
    current = materials.members
    values, next_state = kernel.marks.advance(
        (weight, start // MINUTE, t // MINUTE + 15, *kernel._matrix(current)),
        [{k: r[k] for k in kernel.marks.FIELDS} for r in rows],
        previous,
        kernel.marks.digest(previous),
    )
    encoded = encode({"market": next_state, "firstMs": start})
    return values, encoded


def _evaluate(
    materials, journal, window, packet, kernel, clock, state, receipts, synthetic, *, observed=None
):
    t = window.target_ms
    binding = materials.binding
    require(
        type(journal) is Journal and not journal.pending and not journal.residual,
        "E_FLOW_PROTECT 在途委托或残仓优先保护",
    )
    key = risk_key(materials, window)
    risk_args = {
        "target_ms": t,
        "input_sha256": key,
        "policy_raw": materials.drift,
        "clock": clock,
        "receipts": receipts,
    }
    began = monotonic_ns()
    first = local_risk.check(**risk_args)
    if observed is None:
        rows, groups, now = _heads(
            materials, window, packet, kernel, clock, first.checked_ms, synthetic
        )
        values, encoded = _advance(materials, kernel, window, rows, state)
    else:
        # 仅消费本实例本格已冻结并实收的观察。重新检查库存、风控与组合，不重发预测。
        rows, groups, values, encoded = observed
        now = groups[0].receipt.received_ms
        require(
            not synthetic
            and now <= first.checked_ms
            and all(
                not g.receipt.synthetic
                and g.receipt.target_ms == t
                and g.receipt.input_sha256 == window.digest
                for g in groups
            ),
            "E_FLOW_CLOCK 观察与当前签发时钟或行情不符",
        )
    aux, aux_pin = supplement(
        selection=binding.digests,
        groups=groups,
        roster=window.rank_ids,
        target_ms=t,
        now_ms=t,
        input_sha256=window.digest,
        journal=journal,
        forecasts=rows,
        marks=values,
    )
    final = local_risk.check(**risk_args)
    elapsed = (monotonic_ns() - began + 999999) // 1000000
    require(
        final.anchors == first.anchors
        and now <= final.checked_ms
        and first.checked_ms + first.clock_uncertainty_ms + elapsed < t
        and binding == materials.binding,
        "E_FLOW_CLOCK 计算超时、锚点或选择变化",
    )
    return Forecast(
        binding.digests,
        t,
        window.digest,
        groups,
        aux,
        aux_pin,
        sha(journal.checkpoint()),
        final,
        encoded,
        materials.digest,
    )


def decide(
    materials,
    forecast,
    *,
    journal,
    inventory,
    limits,
    quotes,
    additional_bps,
    now_ms,
    force_exit=frozenset(),
):
    """对本格库存只生成候选。所有假设预留都会丢弃，旧持仓保护不受选择和成本影响。"""
    inputs = {
        "inventory": inventory,
        "limits": limits,
        "quotes": quotes,
        "now_ms": now_ms,
        "force_exit": force_exit,
    }
    fallback = review(journal, None, **inputs)
    if (
        force_exit
        or fallback.handoff
        or journal.pending
        or journal.residual
        or not inventory.risk_known
        or not inventory.reconciled
    ):
        return fallback
    require(
        forecast.selection == materials.binding.digests
        and forecast.manifest_sha256 == materials.digest
        and forecast.journal_pin == sha(journal.checkpoint())
        and limits.seats <= materials.binding.seats
        and forecast.target_ms <= now_ms < forecast.target_ms + REVIEW.step
        and forecast.risk.anchors.input_sha256
        == sha(
            encode(
                [materials.digest, forecast.selection, forecast.target_ms, forecast.input_sha256]
            )
        ),
        "E_FLOW_STATE 预测已过格或库存、选择变化",
    )
    frame = Frame(forecast.target_ms, now_ms, forecast.groups, inventory, quotes, limits)
    strategy = PairNet(
        materials.entries[3],
        selection=forecast.selection,
        journal=journal,
        auxiliary=forecast.auxiliary,
        auxiliary_sha256=forecast.auxiliary_sha256,
        additional_bps=additional_bps,
    )
    intents = strategy(frame)
    require(
        {leg.group for leg in journal.positions}
        <= {i.replaces or i.legs[0].group for i in intents},
        "持仓未完整复评",
    )
    if not intents:
        return replace(fallback, action="FLAT", reason="无合格配对")
    results = [
        priced(review(journal, i, **inputs), frame, journal, strategy.value_change) for i in intents
    ]
    chosen = min(
        results,
        key=lambda x: ("REDUCE_ONLY", "PROTECT_ONLY", "OPEN", "RETAIN", "FLAT").index(x.action),
    )
    # 同一格可有多组同时失去续持依据。任何未核清的旧组都不能被优先级排序吞掉。
    exits = set()
    held = {leg.symbol for leg in journal.positions}
    for intent, result in zip(intents, results, strict=True):
        if result.action in ("PROTECT_ONLY", "REDUCE_ONLY"):
            exits.update(leg.symbol for leg in intent.legs if leg.symbol in held)
    return replace(chosen, state=journal, exit_symbols=tuple(sorted(exits)))
