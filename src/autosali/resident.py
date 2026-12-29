"""管理后台存续期间的匿名观察。无账户、无策略、无委托，只把历史交给新会话。"""

import os
import re
import subprocess
import sys
import time
from threading import Event, Lock, Thread

import httpx

from .demo_fifteen import issued_batch
from .demo_scan import _catalog, quotes, unambiguous
from .demo_target_market import Market
from .okx.demo import clock_error
from .okx.demo_clock import ExchangeTime, ticks
from .okx.features import Features
from .okx.notices import banned_at
from .okx.reviews import quarantined
from .okx.wire import Endpoint, Reader, now_ms
from .updates import deployment, renewal
from .updates.payload import require

ERRORS = (
    OSError,
    ValueError,
    RuntimeError,
    ArithmeticError,
    KeyError,
    TypeError,
    RecursionError,
    httpx.HTTPError,
    subprocess.SubprocessError,
)


class Public(Reader):
    def __init__(self, client):
        super().__init__(client)
        self.clock = ExchangeTime(now_ms, clock_error)
        self.features = Features(clock=self.clock)

    def get(self, endpoint, **query):
        require(endpoint in (Endpoint.TIME, Endpoint.PUBLIC, Endpoint.TICKERS))
        return super().get(endpoint, **query)

    def scan(self):
        bars = self.features
        rows = self.get(Endpoint.PUBLIC, instType="SWAP")
        at = self.server_ms()
        bars.demo_catalog = {"received_ms": at, "code": "0", "data": rows}
        demo, excluded = _catalog(unambiguous(rows), at)
        blocked = banned_at(at) | quarantined(at)
        products = {k: v for k, v in demo.products.items() if k not in blocked}
        bars.match(products, at, isolate=True)
        self.products = {k: v for k, v in products.items() if k in bars.specs}
        return quotes(self, self.products), len(demo.products) + len(demo.excluded) + len(excluded)


class Observation:
    def __init__(self, model, home):
        self.model = model
        self.market = Market(home)
        self.begin_guard = Lock()
        self.done = self.quoted = None
        self.latest = None

    def step(self, public):
        at = public.server_ms()
        cap = self.model.capability
        target = cap.grid.next(at)
        market = self.market
        status = {"digest": cap.digest, "target": target, "phase": "waiting", "latest": self.latest}
        if not self.model.valid(target) or not 0 < target - at <= cap.grid.step:
            return status
        if market.target != target:
            if at >= target - 10000:
                return status
            prices, total = public.scan()
            with self.begin_guard:
                if market.stop.is_set():
                    return status
                market.begin(public.features, prices, total, target, {}, None, observation=cap)
            if market.target != target:
                return status
        if target - 40000 <= at < target - 12000 and self.quoted != target:
            fresh = quotes(public, public.products)
            market.candidates = {s: fresh[s] for s in market.candidates if s in fresh}
            self.quoted = target
        eligible = set(market.candidates)
        ready = market.ready.copy()
        count = len(eligible & ready.keys())
        warm = len((market.warm.copy() | ready.keys()) & eligible)
        status.update(
            eligible=len(eligible),
            warm=warm,
            ready=count,
            phase="loading" if warm < len(eligible) and at < target - 60000 else "waiting",
        )
        if at >= target - 5000 and self.done != target:
            self.done = target
            predictions = []
            names = sorted(
                s
                for s in eligible & ready.keys()
                if target - 60000 <= market.candidates[s][2] < target
            )
            for i in range(0, len(names), 192):
                if public.server_ms() >= target:
                    break
                items = [ready[n] for n in names[i : i + 192]]
                for p, received in issued_batch(
                    self.model, items, market.catalog, public.server_ms, target
                ):
                    predictions.append(
                        {
                            "instId": p.symbol,
                            "mode": p.mode,
                            "up": p.up,
                            "probability": str(p.probability),
                            "mean": str(p.mean),
                            "issued": p.issued,
                            "received": received,
                        }
                    )
            self.latest = {"target": target, "count": len(predictions), "rows": predictions[:256]}
        if self.done == target:
            status.update(phase="complete", latest=self.latest)
        return status


class Resident:
    """观察与交易分时占用行情。GitHub 授权只在隔离的更新子进程中使用。"""

    def __init__(self, home):
        self.home = home
        self.busy = False
        self.status = self.observation = None
        self.guard = Lock()
        self.stop = Event()
        self.refresh = 0
        self.subscribed = None
        self.worker = Thread(target=self._loop, daemon=True, name="autosali-public-observation")
        self.worker.start()

    def _discard(self):
        with self.guard:
            old, self.observation = self.observation, None
        if old:
            with old.begin_guard:
                old.market.close()
        return old

    def yield_market(self):
        self.busy = True
        old = self._discard()
        if not old:
            return None
        market = old.market
        if market.thread:
            market.thread.join(timeout=2.5)
            if market.thread.is_alive():
                return None
        return market.series, market.pages, market.previous

    def close(self):
        self.stop.set()
        self._discard()

    def _update(self, selected):
        # 不把更新进程的输出、授权、代理和调用方环境交给市场线程。
        env = {k: os.environ[k] for k in ("HOME", "TMPDIR", "USER", "LOGNAME") if k in os.environ}
        env.update(
            AUTOSALI_HOME=str(self.home), AUTOSALI_ENV="demo", PATH="/usr/bin:/bin:/usr/sbin:/sbin"
        )
        try:
            with subprocess.Popen(
                [sys.executable, "-IB", "-m", "autosali.updates.renewal"],
                env=env,
                cwd="/",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            ) as child:
                end = time.monotonic() + 120
                while child.poll() is None:
                    if self.stop.wait(1) or time.monotonic() > end:
                        child.terminate()
                        try:
                            child.wait(3)
                        except subprocess.TimeoutExpired:
                            child.kill()
                        break
        except ERRORS:
            pass

    def _selection(self, public):
        cfg = renewal.state(self.home)
        selected = cfg.get("deployment")
        if selected is not None:
            require(
                type(selected) is dict
                and type(selected.get("until")) is int
                and type(selected.get("digest")) is str
                and re.fullmatch(r"[0-9a-f]{64}", selected["digest"])
            )
        subscribed = selected and cfg.get("followDeployment") is True
        if not subscribed:
            self.subscribed = None
        elif cfg.get("nextDeployment"):
            try:
                if renewal.activate(self.home, public.server_ms()):
                    cfg = renewal.state(self.home)
                    selected = cfg["deployment"]
            except ERRORS:
                cfg = renewal.state(self.home)
                if not cfg.get("nextDeployment"):
                    self.refresh = 0
        if subscribed and (
            not cfg.get("nextDeployment") or cfg["nextDeployment"]["until"] <= now_ms()
        ):
            digest = selected["digest"]
            if (self.subscribed != digest or self.refresh < time.monotonic()) and not (
                getattr(self, "updater", None) and self.updater.is_alive()
            ):
                self.subscribed = digest
                self.refresh = time.monotonic() + (
                    900 if selected["until"] - now_ms() < 86400000 else 21600
                )
                self.updater = Thread(
                    target=self._update, args=(selected,), daemon=True, name="autosali-model-check"
                )
                self.updater.start()
        return selected

    def _loop(self):
        public, current, last, sync = None, None, 0, 0
        while not self.stop.is_set():
            delay = 2
            try:
                if not public:
                    if not renewal.state(self.home).get("deployment"):
                        self.stop.wait(delay)
                        continue
                    public = Public(
                        httpx.Client(trust_env=False, timeout=2, follow_redirects=False)
                    )
                if time.monotonic() >= sync:
                    public.sync()
                    # 二次校准可能保留低延时原锚。必须在其寿命到期前获得新锚。
                    age = (ticks() - public.clock.anchor.midpoint) / 1000
                    sync = time.monotonic() + min(35, max(1, 52 - age))
                at = public.server_ms()
                if time.monotonic() >= last:
                    current = self._selection(public)
                    last = time.monotonic() + 2
                if not current:
                    self._discard()
                    self.status = None
                    public.client.close()
                    public = None
                    last = sync = 0
                elif self.busy:
                    self._discard()
                    self.status = {"digest": current["digest"], "phase": "session"}
                elif at >= current["until"]:
                    self._discard()
                    self.status = {"digest": current["digest"], "phase": "expired"}
                else:
                    item = self.observation
                    if not item or item.model.offer != current:
                        self._discard()
                        model = deployment.load(self.home, current["digest"], at)
                        item = Observation(model, self.home)
                        with self.guard:
                            if self.busy or self.stop.is_set():
                                continue
                            self.observation = item
                    if self.busy or self.stop.is_set():
                        continue
                    status = item.step(public)
                    if self.observation is not item:
                        item.market.close()
                        continue
                    self.status = status
                    remaining = status["target"] - public.server_ms()
                    if remaining <= 8500 and item.done != status["target"]:
                        delay = 0.15
            except ERRORS:
                self._discard()
                self.status = {"phase": "invalid", "digest": (current or {}).get("digest")}
                sync = last = 0
                delay = 12
            self.stop.wait(delay)
        self._discard()
        if public:
            public.client.close()
