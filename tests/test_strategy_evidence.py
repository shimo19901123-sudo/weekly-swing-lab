import copy
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import weekly_review as w
from strategy_evidence import analyze_ohlcv, evidence

ASOF='2026-12-04'
CLOCK=datetime(2026,12,6,21,5,tzinfo=w.JST)


def series():
    offsets=[(0,95),(6,110),(12,98),(17,116),(22,104),(28,122)]
    out=[]
    for i in range(310):
        j=i-281
        k=95
        for (a, x),(b,y) in zip(offsets,offsets[1:]):
            if a<=j<=b:k=x+(y-x)*(j-a)/(b-a)
        d=(date.fromisoformat(ASOF)-timedelta(days=309-i)).isoformat()
        out.append(dict(date=d,open=k,high=k+1,low=k-1,close=k,volume=800 if 18<=j<=22 else 1000))
    return out


def statuses(rows):
    return {r['key']:r['status'] for r in rows['items']}


class StrategyTest(unittest.TestCase):
    def test_bar_cutoff_and_mechanics(self):
        bars=series()
        first=analyze_ohlcv(bars,ASOF,{})
        later=dict(bars[-1], date='2026-12-07',close=100000,high=100010)
        self.assertEqual(first,analyze_ohlcv(bars+[later],ASOF,{}))
        self.assertEqual(analyze_ohlcv(bars[:-1],ASOF,{}),{})
        self.assertEqual(first['structure'],'higher')
        self.assertTrue(first['pullback']['holds'])
        self.assertTrue(first['pullback']['breaks'])
        self.assertLess(first['pullback']['volumeRatio'],1)
        self.assertIsNotNone(first['ma300Slope5'])

    def test_distinguish_missing_from_no_match_and_verified(self):
        base={'technicalEvidence':analyze_ohlcv(series(),ASOF,{}),
              'candleAnalysis':{'status':'observed','asOf':ASOF,'availableBars':65,'patterns':[]},
              'shortEvidence':{'asOf':'2026-12-07','deltaPp':0.2,'source':'https://www.jpx.co.jp/a'},
              'sectorEvidence':{'asOf':'2026-12-03','fiveDay':3,'topixFiveDay':1,'source':'https://www.jpx.co.jp/b'}}
        learn={'status':'insufficient_data','totalCompleteWeeks':1,'minimumWeeks':16}
        s=statuses(evidence(base,ASOF,learn))
        self.assertEqual((s['sakata'],s['short'],s['sector'],s['learning']),('no_match','unavailable','unavailable','not_applied'))
        base['shortEvidence']['asOf']=ASOF
        base['sectorEvidence']['asOf']=ASOF
        s=statuses(evidence(base,ASOF,learn))
        self.assertEqual((s['short'],s['sector']),('observed','partial'))

    def test_frozen_evidence_and_report_are_identical(self):
        stock=dict(code='1234',name='Fixture',gainPct=9,close=322,volumeDay=10000,turnoverThousand=50000,
                   candleAnalysis={'status':'observed','asOf':ASOF,'availableBars':65,'patterns':[]},
                   technicalEvidence=analyze_ohlcv(series(),ASOF,{}))
        self.assertFalse(w.confirmed_candidate(stock, ASOF, '2026-12-06'))
        # Synthetic fixture satisfies the current hard gate; no live data is implied.
        stock.update({k:300 for k in ('ma5','ma25','ma75','ma100','ma200','ma250','ma300')})
        stock.update(dailyLiquidityVerified=True,volumeDayAsOf=ASOF,earningsVerified=True,
                     verifiedOn=ASOF,earningsReviewSource='https://example.com/ir',
                     earningsReviewStart='2026-12-07',earningsReviewEnd='2026-12-11',
                     earningsReviewBasis='manual_official_ir',rsi=60,volumeRatio=1.5,creditBuy=100,creditSell=50,
                     creditDelta=-10,volumeProfile={'support':300,'resistance':380})
        self.assertTrue(w.confirmed_candidate(stock, ASOF, '2026-12-06'))
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)
            with patch.multiple(w,SUNDAY_PICKS=f/'sunday.json',LEARNING=f/'learning.json',WEEKEND=f/'weekend.json'), patch.object(w,'fetch_candle_shapes',side_effect=AssertionError('already dated')):
                w.write_json(w.LEARNING,{'status':'insufficient_data','totalCompleteWeeks':1})
                s=w.freeze({'asOf':ASOF,'candidates':[stock]},clock=CLOCK)
                expected=copy.deepcopy(s['universe'][0]['strategyEvidence'])
                revised=dict(stock,close=1000)
                same=w.freeze({'asOf':ASOF,'candidates':[revised]},clock=CLOCK)
                self.assertEqual(s,same)
                self.assertEqual(s['pickedCodes'],['1234'])
                self.assertEqual(w.review_entry(s['universe'][0],True,(120,130,'fixture'))['strategyEvidence'],expected)
                with self.assertRaises(ValueError):
                    w.freeze({'asOf':'2026-11-27','candidates':[]},clock=CLOCK)

if __name__=='__main__':unittest.main()
