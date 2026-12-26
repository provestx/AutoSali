"""Optional public GET only. Run in a new directory to preserve prior snapshots."""
import datetime as dt
import hashlib
import json
import time
import urllib.parse
import subprocess
from pathlib import Path

H = 3600000
START = int(dt.datetime(2026,10,6,tzinfo=dt.timezone.utc).timestamp()*1000)
END = START + 80*24*H
SYMBOL = 'BTC-USDT-SWAP'
SOURCES = {'fund':'public/funding-rate-history','trade':'market/history-candles',
           'mark':'market/history-mark-price-candles'}

def fetch():
    root = Path('raw')
    root.mkdir()
    manifest = {}
    for kind,path in SOURCES.items():
        cursor = END
        while cursor > START:
            params = dict(instId=SYMBOL, after=cursor, limit=100)
            if kind != 'fund':
                params['bar']='1H'
            url = 'https://www.okx.com/api/v5/'+path+'?'+urllib.parse.urlencode(params)
            for attempt in range(4):
                try:
                    data = subprocess.check_output(["curl","-fsS","--max-time","20",url])
                    payload = json.loads(data)
                    if payload['code']=='0' and payload['data']:
                        break
                except (OSError, ValueError, subprocess.CalledProcessError):
                    pass
                time.sleep(2**attempt)
            else:
                raise RuntimeError(url)
            name = f'{kind}-{cursor}.json'
            (root/name).write_bytes(data)
            manifest[name] = dict(url=url,sha256=hashlib.sha256(data).hexdigest(),
                                  retrieved=dt.datetime.now(dt.timezone.utc).isoformat())
            last = int(payload['data'][-1]['fundingTime' if kind=='fund' else 0])
            if last >= cursor:
                raise ValueError('pagination stalled')
            cursor = last
            print(name, last,flush=True)
            time.sleep(.2)
    Path('manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')

if __name__=='__main__':
    fetch()
