import os
from decimal import Decimal
from itertools import product
from pathlib import Path

from autosali.abi.runtime import Round, Snapshot
from autosali.strategies.contract import encode
from autosali.strategies.intent import Policy
from autosali.updates import components
from autosali.updates.payload import decode, sha

ROOT = Path(__file__).resolve().parents[1] / Path("docs/components-v1/abi")
T = 1796083200000
outputs = []
for mode, h in (("3min", 180), ("15min", 900), ("1d", 86400)):
    for m, w, s in product((1, 2), repeat=3):
        data = decode((ROOT / "model-1.json").read_bytes())
        model = data["manifest"]
        model.update(version=f"43.1.{m}", defaultHorizonSeconds=h)
        model["heads"][0]["horizonSeconds"] = h
        for field in ["weights", "vectors"]:
            data[field] = {str(h): data[field]["900"]}
        data["weights"][str(h)]["returnBps"][1] += 100000 * (w - 1)
        data["vectors"][str(h)]["expected"]["returnBps"] += 100000 * (w - 1)
        weights = {
            "weights": data["weights"],
            "vectors": data["vectors"],
            "version": f"3.1.{w}",
            "validFromMs": model["validFromMs"],
            "validUntilMs": model["validUntilMs"],
            "layout": sha(
                encode(
                    [
                        model[k]
                        for k in ("id", "runtime", "heads", "native", "extrapolated", "universe")
                    ]
                )
            ),
        }
        rule = decode((ROOT / "strategy-1.json").read_bytes())
        rule.update(
            engine="probability-mean.v1",
            horizons=[180, 900, 86400],
            version=f"9.0.{s}",
            id="shared",
            stopLossBps=29 + s,
        )
        policy = Policy.parse(rule)
        name = "BTC-USDT-SWAP"
        if os.getenv("AUTOSALI_ORIGINAL_ABI") == "1":
            raw = encode(
                {"manifest": model, "weights": weights["weights"], "vectors": weights["vectors"]}
            )
            p = components.verify(
                raw, {"manifest": model, "digest": sha(raw), "bytes": len(raw)}, "model"
            )
            r = Round(Snapshot(p.capability(h), policy, 5), T, [name])
        else:
            from autosali.abi.mode_release import assemble

            state = assemble(mode, encode(model), encode(weights), policy, 5)
            r = state.start(mode, T, [name])
            p = state.predictor
        bars = [
            {
                "symbol": name,
                "openMs": T - (4 - i) * 60000,
                "confirmed": True,
                "readyMs": T - 20000,
                "close": v,
                "volume": 1,
            }
            for i, v in enumerate([1, 1, 2])
        ]
        pred = p.predict(name, h, T, T - 2500, bars)
        intent = r.register(name, pred, T - 1000, {}, Decimal(10))
        outputs.append(repr((pred, intent)))
print(components.__file__, len(outputs), sha(encode(outputs)))
