"""Read-only historical execution diagnostics for the sealed paper ledger."""
import argparse
import csv
import datetime as dt
import gzip
import io
import json
import math
import re
import subprocess
import tarfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from collect import META,get,rows
from common import API,ROOT,H,INPUTS,ms,sha,utc,require,table,js,dump
from audit import prices

EVIDENCE=ROOT/'micro'
STORE=ROOT/'local'/'depth'
BOOK_PREFIX='https://static.okx.com/cdn/okx/match/orderbook/'
COLS='case part symbol t window method lag action qty_base contract_size open'


def sample():
    with (ROOT/'diagnostics/minute_flags.csv').open() as f:
        flagged={(r['part'],r['symbol'],r['utc'],r['method'],r['lag'])
                 for r in csv.DictReader(f) if r['above_total']=='1'}
    chosen=[]
    for part in ['validation','holdout']:
        base=defaultdict(lambda:defaultdict(list))
        special=[]
        with gzip.open(ROOT/'results'/part/'ledger.csv.gz','rt') as f:
            for e in csv.DictReader(f):
                if not float(e['delta']):
                    continue
                sym=e['symbol']
                t=int(e['t'])
                if e['lag']=='2':
                    base[sym][t].append(e)
                if (part,sym,utc(t),e['method'],e['lag']) in flagged:
                    special.append(('flag',e))
        selected=[]
        for sym in sorted(base):
            def rank(t,s=sym,p=part):
                return sha(f'R02|{p}|{s}|{t}'.encode())
            selected.extend(('sample',e) for e in base[sym][min(base[sym],key=rank)])
        selected.extend(special)
        bars={}
        for tag,e in selected:
            sym=e['symbol']
            if sym not in bars:
                bars[sym]=prices(INPUTS,sym,'trade',part)[0]
            t=int(e['t'])
            lag=int(e['lag'])
            b=bars[sym][t-lag*H]
            chosen.append((tag,part,sym,t,e['window'],e['method'],lag,e['action'],
                           e['delta'],round(b.base/b.contracts,10),e['open']))
    return chosen


def samples():
    with (EVIDENCE/'sample.csv').open() as f:
        return list(csv.DictReader(f))


def catalog(sym,t,module):
    day=utc(t+8*H if module==1 else t)[:10]
    url=API+'public/market-data-history?'+urlencode({'module':module,'instType':'SWAP',
        'instFamilyList':sym.removesuffix('-SWAP'),'dateAggrType':'daily','begin':ms(day),'end':ms(day)})
    data=json.loads(get(url))['data'][0]['details']
    if not data:
        return {'api':META[url],'item':None}
    items=data[0]['groupDetails']
    require(len(items)==1,(sym,t,module))
    item=items[0]
    require(item['filename'].startswith(sym+'-') and day in item['filename'] and
            item['url'].startswith('https://static.okx.com/cdn/'),item['filename'])
    return {'api':META[url],'item':item}


def build_catalog():
    result={}
    for s,t in sorted({(r['symbol'],int(r['t'])) for r in samples()}):
        key=f'{s}@{t}'
        result[key]={str(m):catalog(s,t,m) for m in [1,4]}
        print(key,[x['item']['sizeMB'] if x['item'] else None for x in result[key].values()],flush=True)
    js(EVIDENCE/'catalog.json',result)


if __name__=='__main__':
    import sys
    if sys.argv[1]=='sample':
        table(EVIDENCE/'sample.csv',COLS,sample())
    elif sys.argv[1]=='catalog':
        build_catalog()
