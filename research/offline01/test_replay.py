import copy
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import replay as r


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = r.audit()

    def test_grid(self):
        self.assertEqual(len(self.rows),1920)
        self.assertEqual(self.rows[-1][0],r.END-r.H)

    def test_bad_candles(self):
        for i,val in [(1,'nan'),(2,'0.5'),(5,'0')]:
            row = ['0','1','2','1','2','1']
            row[i] = val
            with self.assertRaises(ValueError):
                r.candle(row,'mark')

    def test_tamper(self):
        with patch.object(Path,'read_bytes',return_value=b'{}'):
            with self.assertRaises(ValueError):
                r.audit()

    def test_missing_page(self):
        pages = json.loads((r.ROOT/'manifest.json').read_text())
        del pages['trade-'+str(r.END)+'.json']
        with patch.object(Path,'read_text',return_value=json.dumps(pages)):
            with self.assertRaises(ValueError):
                r.audit()

    def test_future_isolation(self):
        i = 1536
        data = copy.deepcopy(self.rows)
        for row in data[i-1:]:
            row[1][3] *= 99
        self.assertEqual(r.fit(data[:i]),r.fit(self.rows[:i]))
        self.assertEqual(r.target(data,i,0),r.target(self.rows,i,0))
        self.assertEqual(r.simulate(data,768,1152,0,1),r.simulate(self.rows,768,1152,0,1))

    def test_funding_and_costs(self):
        for direction in (-1,1):
            data = [(i*r.H,[100,101,99,100,1,500],[100,101,99,100],.001 if i%8==0 else 0)
                    for i in range(34)]
            with patch.object(r,'target',return_value=direction*.01):
                info,ledger = r.simulate(data,31,34,0,1)
            self.assertEqual(info['funding_paid'],direction*.001)
            self.assertEqual(info['fees'],.001)
            self.assertEqual(info['slip'],.0006)
            self.assertAlmostEqual(ledger[-1][-1],10000-.0016-direction*.001)

    def test_capacity_reject(self):
        data = copy.deepcopy(self.rows)
        data[28][1][5] = .001
        info,_ = r.simulate(data,30,32,0,1)
        self.assertEqual((info['rejects'],info['fills']),(1,0))

    def test_unclosed_fails(self):
        data = copy.deepcopy(self.rows)
        data[29][1][5] = .001
        with self.assertRaises(ValueError):
            r.simulate(data,30,32,0,1)

    def test_ledger_reconciliation(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            result = r.run(out)
            with (out/'ledger.csv').open() as f:
                ledger = list(csv.DictReader(f))
            self.assertEqual(len(ledger),4608)
            for idx in range(0,len(ledger),384):
                block = ledger[idx:idx+384]
                last = block[-1]
                info = result[last['fold']][last['method']+last['costs']]
                net = sum(-float(x['delta'])*float(x['price'] or 0)
                          -float(x['fee'])-float(x['funding']) for x in block)
                self.assertAlmostEqual(net,float(last['equity'])-r.CAPITAL)
                self.assertAlmostEqual(net/100,info['net_pct'])
                self.assertEqual(float(last['position']),0)

    def test_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder)
            import shutil
            for name in ['fetch.py','replay.py','manifest.json']:
                shutil.copy(r.ROOT/name,dest)
            shutil.copytree(r.ROOT/'raw',dest/'raw')
            subprocess.run([sys.executable,'-B','replay.py'],
                           cwd=dest,check=True,stdout=subprocess.DEVNULL)
            for name in ['ledger.csv','summary.json']:
                self.assertEqual((dest/'results'/name).read_bytes(),
                                 (r.ROOT/'results'/name).read_bytes())
