"""把可信 BCD 读取器的独立数值映射为预测。绝不从方向反推概率。"""

from decimal import Decimal as D

from autosali.updates.payload import require
from autosali.updates.research_replay import BTC, ETH, QUANTILES, finite
from autosali.updates.targets import SINGLE

from .contracts import TRANSFER, Prediction


def forecast(deployment, item, output, catalog_digest, received):
    cap = deployment.capability
    req = item["request"]
    t = req["target_start_ms"]
    symbol = req["primary"]["symbol"]
    mode = cap.route(symbol, t)
    external = mode == TRANSFER
    require(
        output["target_start_ms"] == t
        and output["target_end_ms"] == t + cap.grid.step
        and output["horizon_seconds"] == req["horizon_seconds"] == cap.grid.seconds
        and output["symbol"] == symbol
        and output["build"] == cap.version
        and output["input_cutoff_utc_ms"] == t - 60000
        and output["observation_freeze_ms"] == t - 10000
        and output["scope"] == "okx-demo-prediction"
        and output["environment"] == "okx-demo"
        and output["demo_input"] is True
        and output["orders_allowed"]
        is output["execution_enabled"]
        is output["live_enabled"]
        is output["component_approved"]
        is output["signal_qualified"]
        is output["simulated_clock"]
        is False
        and output["zip_sha256"] == cap.digest
        and output["catalog_sha256"] == catalog_digest
        and output["model_frozen_ms"] == deployment.info["frozen"]
        and output["receipt_deadline_exclusive_ms"] == t
        and t - 5000 <= output["inference_started_ms"] <= output["issued_at_ms"] < t
        and t - 5000 <= received < t
        and output["issued_at_ms"] <= received + 250,
        "部署、用途、目标币、冻结时间或回执与本次预测不符",
    )
    quality = "unvalidated-transfer" if external else "native-demo"
    if deployment.info["runtime"] != SINGLE:
        require(
            output["native_symbol"] == BTC
            and output["eligible_market"] is True
            and output["mode"] == mode
            and output["risk_status"] == quality
            and output["extrapolated"] is output["experimental"] is external
            and output["peer_symbol"] == (BTC if symbol == ETH else ETH)
            and output["volume_unit"] == "contracts"
            and output["valid_until_ms"] == cap.until
            and (
                not external
                or (
                    req["extrapolate"] is True
                    and output["contract_value"] == req["instrument"]["ctVal"]
                    and req["instrument"]["instId"] == symbol
                )
            ),
            "目标合约、原生或外推资格与签名路由不符",
        )
    values = [output[k] for k in ("probability_up", "decision_score", "return_bps", *QUANTILES)]
    require(
        all(finite(x) for x in values)
        and 0 < values[1] < 1
        and output["decision_up"] is (values[1] >= 0.5),
        "模型方向或数值异常",
    )
    p, score, mean, lo, mid, hi = [D(str(x)) for x in values]
    return Prediction(
        cap.digest,
        cap.version,
        symbol,
        cap.grid.seconds,
        t,
        output["input_cutoff_utc_ms"],
        output["issued_at_ms"],
        min(t + cap.grid.step, cap.until),
        mode,
        quality,
        cap.scope,
        p,
        output["decision_up"],
        score,
        mean,
        lo,
        mid,
        hi,
        output["decision_source"],
        output["mean_source"],
        tuple(output["quantile_sources"]),
    ).check(cap, symbol, t)
