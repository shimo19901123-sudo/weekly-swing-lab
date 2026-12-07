import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import update_data as updater
import weekly_review as review


class RefreshSafety(unittest.TestCase):
    def test_fixed_code_absent_from_ranking_and_no_midday_final(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = {'version': 1, 'weeks': [{'asOf': '2026-12-04',
                'selectionMode': 'pretrade_locked', 'pickedCodes': ['1234']}]}
            path = root / 'sunday_picks.json'
            path.write_text(json.dumps(original), encoding='utf-8')
            data = {'asOf': '2026-12-04', 'candidates': []}
            bars = pd.DataFrame({'Open': [100, 105], 'Close': [104, 110],
                                 'Volume': [10000, 20000]},
                index=pd.DatetimeIndex(['2026-12-07', '2026-12-11'], tz='Asia/Tokyo'))
            with patch.object(updater, 'ROOT', root):
                updater.refresh_week_quotes(data, datetime(2026, 12, 11, 12, tzinfo=updater.JST),
                    lambda *args: bars)
                row = data['fixedQuoteRecords']['1234']
                self.assertEqual(row['mondayOpen'], 100)
                self.assertEqual(row['latestClose'], 104)
                self.assertTrue(row['latestQuoteIsIntraday'])
                self.assertNotIn('fridayClose', row)
                updater.refresh_week_quotes(data, datetime(2026, 12, 11, 18, tzinfo=updater.JST),
                    lambda *args: bars)
                self.assertEqual(data['fixedQuoteRecords']['1234']['fridayClose'], 110)
                def fail(*args):
                    raise RuntimeError('fixture retrieval failed')
                updater.refresh_week_quotes(data, datetime(2026, 12, 11, 19, tzinfo=updater.JST), fail)
                row = data['fixedQuoteRecords']['1234']
                self.assertEqual(row['fridayClose'], 110)
                self.assertEqual(row['latestQuoteStatus'], 'failed')
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), original)

    def test_secondary_earnings_gate(self):
        self.assertTrue(review.earnings_in_week({'earningsSecondaryDates':['2026-12-09']},
            '2026-12-07', '2026-12-11'))
        self.assertFalse(review.earnings_in_week({}, '2026-12-07', '2026-12-11'))

    def test_missing_verification_is_not_formal_pick(self):
        row = {k: 100 for k in ('ma5','ma25','ma75','ma100','ma200','ma250','ma300',
              'volumeDay','creditBuy','creditSell')}
        row.update(close=100, rsi=60, volumeRatio=2, creditDelta=-10,
                   dailyLiquidityVerified=True, volumeDayAsOf='2026-12-04',
                   volumeProfile={'support':90,'resistance':125})
        self.assertFalse(review.confirmed_candidate(row, '2026-12-04'))
        row.update(earningsVerified=True, verifiedOn='2026-12-04')
        self.assertTrue(review.confirmed_candidate(row, '2026-12-04'))
        row['volumeProfile']['resistance'] = 110
        self.assertFalse(review.confirmed_candidate(row, '2026-12-04'))


if __name__ == '__main__':
    unittest.main()
