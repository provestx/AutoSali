"""Offline only. No account, trading or network calls."""
import csv
import datetime as dt
import hashlib
import json
import math
import statistics
from pathlib import Path
from fetch import START, END, SYMBOL, H, SOURCES

ROOT = Path(__file__).resolve().parent
SIZE = .01
CAPITAL = 10000


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def candle(row, kind):
    require(len(row) == (9 if kind == 'trade' else 6) and row[-1] == '1', row)
    nums = list(map(float, row[1:-1]))
    require(all(math.isfinite(x) and x > 0 for x in nums), row)
    o, h, l, c = nums[:4]
    require(l <= min(o,c) <= max(o,c) <= h, row)
    if kind == 'trade':
        require(math.isclose(nums[4]*.01, nums[5]), row)
    return nums


def audit():
    series = {k:{} for k in SOURCES}
    pages = json.loads((ROOT/'manifest.json').read_text())
    for name, meta in pages.items():
        raw = (ROOT/'raw'/name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == meta['sha256'], name)
        kind = name.split('-')[0]
        payload = json.loads(raw)
        require(payload['code']=='0' and payload['data'], name)
        prev = int(name.split('-')[1].split('.')[0])
        for row in payload['data']:
            if kind == 'fund':
                t = int(row['fundingTime'])
                val = float(row['realizedRate'])
                require(row['instId']==SYMBOL and math.isfinite(val), row)
            else:
                t = int(row[0])
                val = candle(row, kind)
            require(t < prev and t not in series[kind], (kind,t))
            series[kind][t] = val
            prev = t
    for kind, values in series.items():
        step = H*8 if kind=='fund' else H
        require({t for t in values if t>=START} == set(range(START,END,step)),kind)
    return [(t, series['trade'][t], series['mark'][t], series['fund'].get(t,0))
            for t in range(START,END,H)]


def momentum(rows, i):
    # Skip the entire hour just before the proposed execution.
    return rows[i-2][1][3]/rows[i-26][1][3]-1


def fit(train):
    return statistics.median(abs(momentum(train,i)) for i in range(26,len(train)))


def target(rows,i,threshold):
    x = momentum(rows,i)
    return SIZE * ((x > threshold) - (x < -threshold))


def simulate(rows,start,stop,threshold,mult):
    pos = fees = slip = funding = turnover = 0.
    cash = peak = CAPITAL
    worst = 0.
    ledger = []
    for i in range(start,stop):
        t, trade, mark, rate = rows[i]
        # Funding is charged to positions carried into the timestamp.
        charge = pos*mark[0]*rate
        funding += charge
        cash -= charge
        desired = 0 if i==stop-1 else target(rows,i,threshold)
        delta = desired-pos
        status = 'hold'
        if delta:
            if abs(delta) > rows[i-2][1][5]*.0001 or abs(desired)*trade[0] > CAPITAL*.2:
                status = 'reject'
                delta = 0
            else:
                status = 'fill'
        price = trade[0]*(1+math.copysign(.0003*mult,delta)) if delta else trade[0]
        fee = abs(delta)*price*.0005*mult
        impact = delta*(price-trade[0])
        fees += fee
        slip += impact
        turnover += abs(delta)*price
        cash -= delta*price+fee
        pos += delta
        equity = cash+pos*mark[3]
        peak = max(peak,equity)
        worst = min(worst,equity/peak-1)
        ledger.append([dt.datetime.fromtimestamp(t/1000,dt.timezone.utc).isoformat(),
                       desired,status,delta,price if delta else '',pos,fee,impact,charge,equity])
    require(pos==0,'unclosed position at boundary')
    summary = dict(net_pct=(cash/CAPITAL-1)*100,dd_pct=worst*100,
                   gross_usdt=cash-CAPITAL+fees+slip+funding,
                   fees=fees,slip=slip,funding_paid=funding,turnover=turnover,
                   fills=sum(x[2]=='fill' for x in ledger),
                   rejects=sum(x[2]=='reject' for x in ledger))
    return {k:round(v,8) for k,v in summary.items()}, ledger


def run(out):
    rows = audit()
    out.mkdir(exist_ok=True)
    results = {}
    with (out/'ledger.csv').open('w',newline='') as f:
        writer = csv.writer(f)
        writer.writerow('fold method costs utc target status delta price position fee impact funding equity'.split())
        for fold,day in [('validation1',32),('validation2',48),('holdout',64)]:
            start,stop = day*24,(day+16)*24
            threshold = fit(rows[:start])
            results[fold] = {'threshold':threshold}
            for method,tau in [('sign',0),('median',threshold)]:
                for mult in (1,2):
                    info, ledger = simulate(rows[:stop],start,stop,tau,mult)
                    results[fold][method+str(mult)] = info
                    writer.writerows([fold,method,mult,*row] for row in ledger)
    (out/'summary.json').write_text(json.dumps(results,indent=2)+'\n')
    return results


if __name__=='__main__':
    print(json.dumps(run(ROOT/'results'),indent=2))
