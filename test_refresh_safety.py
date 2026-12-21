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

    def test_jpx_margin_share_row(self):
        from jpx_margin import parse_line
        line = 'B テスト株式 プライム 貸 12340 JP0000000000 株数 Shs. 12,700 3,700 0.1% 93,400 6,300 0.8% 5,300 2,000 7,400 1,700 40,800 ▲ 300 52,600 6,600'
        code, row = parse_line(line)
        self.assertEqual(code, '1234')
        self.assertEqual(row['creditBuy'], 93400)
        self.assertEqual(row['creditSell'], 12700)
        self.assertEqual(row['creditPreviousBuy'], 87100)
        self.assertEqual(row['creditPreviousSell'], 9000)
        self.assertIsNone(parse_line(line.replace('93,400','93,401')))
        self.assertIsNone(parse_line(line.replace('株数 Shs.','金額 Val.')))

    def test_short_disclosure_fraction_and_prior_report(self):
        from jpx_shorts import parse_sheet
        df=pd.DataFrame([
            ['銘柄コード','商号・名称・氏名','計算年月日','空売り残高割合',
             '空売り残高数量','直近計算年月日','直近空売り残高割合'],
            ['1234','Example Fund','2026-12-03',0.006,10000,'2026-12-01',0.005],
            ['1234','個人','2026-12-03',0.006,10000,'2026-12-01',0.005],
        ])
        rows=parse_sheet(df,'2026-12-07','https://www.jpx.co.jp/example.xls',{'1234'})
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['ratioPct'],0.6)
        self.assertEqual(rows[0]['deltaPp'],0.1)
        self.assertEqual(rows[0]['publishedOn'],'2026-12-07')
        self.assertEqual(parse_sheet(df,'2026-12-07','',{'9999'}),[])

    def test_permission_guard_prevents_download(self):
        import jpx_margin, jpx_shorts
        for module,refresh,key in ((jpx_margin,jpx_margin.refresh_margin,'credit'),
                                   (jpx_shorts,jpx_shorts.refresh_shorts,'short')):
            stocks=[{'code':'1234','creditBuy':100}]
            with patch.dict('os.environ',{'JPX_REPUBLICATION_AUTHORIZED':''}), patch.object(module,'get') as get:
                refresh(stocks)
                get.assert_not_called()
            self.assertEqual(stocks[0][key+'FetchStatus'],'license_required')
            self.assertEqual(stocks[0]['creditBuy'],100)

    def test_legacy_candidates_retried(self):
        rows=[{'code':'1234','gainPct':10,'close':1000},
              {'code':'5678','gainPct':20,'close':1000},
              {'code':'9999','gainPct':30,'close':1000}]
        self.assertEqual([x['code'] for x in updater.refresh_targets(rows)],['1234','5678'])

    def test_performance_excludes_retrospective_and_incomplete(self):
        def report(asof,mode,complete,profits):
            return dict(asOf=asof,selectionMode=mode,complete=complete,learningEligible=True,
                        expectedCount=len(profits),picks=[{'grossProfit100':x} for x in profits])
        rows=[report('2026-11-06','pretrade_locked',True,[1000,-500]),
              report('2026-11-13','pretrade_locked',True,[-1000]),
              report('2026-11-20','pretrade_locked',False,[99999]),
              report('2026-10-30','retrospective_initial_reference',True,[99999])]
        result=review.performance_summary(rows)
        self.assertEqual(result['grossProfit100Total'],-500)
        self.assertEqual(result['weeklyRealizedDrawdownYen'],1000)
        self.assertEqual(result['trades'],3)
        self.assertEqual(result['profitFactor'],0.6667)
        self.assertEqual(result['weeklySeries'][-1]['cumulative'],-500)
        self.assertEqual(result['monthlyProfit'],{'2026-11':-500})
        self.assertEqual(result['maxLosingWeeks'],1)

    def test_atomic_json_refuses_nan_and_keeps_previous(self):
        from safe_json import atomic_json_write
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'test.json'
            atomic_json_write(target,{'valid':123})
            with self.assertRaises(ValueError):
                atomic_json_write(target,{'invalid':float('nan')})
            self.assertEqual(json.loads(target.read_text(encoding='utf-8')),{'valid':123})
            self.assertEqual(list(Path(folder).iterdir()),[target])

    def test_old_policy_reports_cannot_train_new_policy(self):
        row={'asOf':'2026-12-04','complete':True,'learningEligible':True,
             'selectionMode':'pretrade_locked','universeResults':[]}
        result=review.calculate_learning([row])
        self.assertEqual(result['totalCompleteWeeks'],0)
        row['learningPolicyVersion']=2
        self.assertEqual(review.calculate_learning([row])['totalCompleteWeeks'],1)

    def test_rank_market_coverage_and_permissions(self):
        from unittest.mock import Mock
        fetch=Mock(side_effect=AssertionError('should not download'))
        with patch.dict('os.environ',{'TRADERS_REPUBLICATION_AUTHORIZED':''}):
            with self.assertRaises(PermissionError):
                updater.fetch_weekly_universe(fetcher=fetch)
        fetch.assert_not_called()
        def row(code,market,pct):
            return {'code':code,'market':market,'close':1000,'gainPct':pct}
        pages=[('2026-12-04',[row('1234','P',10)]),
               ('2026-12-04',[row('1234','P',10),row('2345','P',9)]),
               ('2026-11-27',[row('3456','S',8)]),
               ('2026-12-04',[row('4567','G',7)])]
        coverage={}
        with patch.dict('os.environ',{'TRADERS_REPUBLICATION_AUTHORIZED':'true'}), patch.object(updater,'parse_ranking',side_effect=pages):
            fetch=Mock(return_value='fixture')
            day,rows=updater.fetch_weekly_universe(coverage,fetch)
        self.assertEqual(day,'2026-12-04')
        self.assertEqual([x['code'] for x in rows],['1234','2345','4567'])
        self.assertEqual(coverage['shortfall'],297)
        self.assertEqual(coverage['pages'][2]['status'],'failed')
        self.assertIn('/week/tp/all',fetch.call_args_list[1].args[0])
        self.assertIn('/week/ts/all',fetch.call_args_list[2].args[0])
        self.assertIn('/week/tg/all',fetch.call_args_list[3].args[0])

    def test_refresh_stage_isolation_and_streak(self):
        data={}
        def fail():
            raise RuntimeError('synthetic error')
        for _ in range(2):
            updater.run_refresh_stage(data,'credit',fail)
        self.assertEqual(data['refreshStages']['credit']['consecutiveFailures'],2)
        rows=[{'status':'retrieved'}]
        updater.run_refresh_stage(data,'quotes',lambda:None,rows,'status')
        self.assertEqual(data['refreshStages']['quotes']['status'],'retrieved')
        self.assertEqual(data['refreshStages']['credit']['status'],'failed')
        updater.run_refresh_stage(data,'credit',lambda:None,rows,'status')
        self.assertEqual(data['refreshStages']['credit']['consecutiveFailures'],0)
        self.assertIsNotNone(data['refreshStages']['credit']['lastSuccessAt'])
        rows[0]['status']='license_required'
        updater.run_refresh_stage(data,'credit',lambda:None,rows,'status')
        self.assertEqual(data['refreshStages']['credit']['status'],'license_required')

    def test_selection_diagnostics_reports_all_blockers_and_preserves_input(self):
        row={'code':'1234','gainPct':10,'close':1000,
             'volumeDay':50000,'turnoverThousand':60000,'volumeDayAsOf':'2026-12-04',
             'dailyLiquidityVerified':True,'rsi':90,'earnings':'2026-12-09'}
        data={'asOf':'2026-12-04','candidates':[row]}
        before=json.dumps(data,sort_keys=True)
        result=review.selection_diagnostics(data,'2026-12-06')
        self.assertEqual(result['counts'],{'verified':0,'missing':0,'excluded':1})
        keys={x['key'] for x in result['rows'][0]['issues']}
        self.assertTrue({'creditBuy','creditSell','creditDelta','earningsVerification',
                         'earningsInWeek','rsiOverheat','riskReward','ma300'}.issubset(keys))
        self.assertEqual(json.dumps(data,sort_keys=True),before)
        self.assertFalse(review.confirmed_candidate(row,'2026-12-04','2026-12-06'))

    def test_private_jquants_ranking_uses_adjusted_comparison_and_exact_turnover(self):
        from personal_jquants import ranking_rows, margin_rows
        d,p='2026-12-04','2026-11-27'
        master=[{'Date':d,'Code':'12340','CoName':'Test','Mkt':'0111','ProdCat':'011'},
                {'Date':d,'Code':'12350','CoName':'ETF','Mkt':'0109','ProdCat':'014'}]
        latest=[{'Date':d,'Code':'12340','C':1100,'AdjC':550,'Vo':50000,'Va':55000000}]
        prior=[{'Date':p,'Code':'12340','AdjC':500}]
        rows,total,missing=ranking_rows(master,latest,prior,d,p)
        self.assertEqual((total,missing,len(rows)),(1,0,1))
        self.assertAlmostEqual(float(rows[0]['previousClose']),1000)
        self.assertEqual(rows[0]['turnoverYen'],55000000)
        with self.assertRaises(ValueError):
            ranking_rows(master,latest,prior,d,d)
        records=[{'Date':d,'Code':'12340','PubDate':'2026-12-07','LongVol':1200,'ShrtVol':400}]
        self.assertEqual(margin_rows(records,d,'2026-12-06'),[])
        self.assertEqual(margin_rows(records,d,'2026-12-07')[0]['buy'],1200)

    def test_pattern_coverage_and_contiguous_candles(self):
        days=['2026-11-30','2026-12-01','2026-12-02','2026-12-03','2026-12-04']
        values=[(100,105,99,104),(104,108,103,107),(107,111,106,110),
                (110,115,109,114),(112,118,111,117)]
        bars=[dict(date=d,open=o,high=h,low=l,close=c,volume=10000)
              for d,(o,h,l,c) in zip(days,values)]
        r=review.candle_shapes(bars,days[-1])
        self.assertEqual(r['status'],'observed')
        coverage={x['name']:x for x in r['patternCoverage']}
        self.assertEqual(len(coverage),57)
        self.assertEqual(coverage['赤三兵']['state'],'matched')
        self.assertEqual(coverage['三尊天井']['state'],'insufficient')
        self.assertEqual(coverage['陰の抱き線']['state'],'not_matched')
        self.assertEqual(coverage['波高い線']['state'],'insufficient')
        self.assertEqual(review.candle_shapes(bars+[bars[-1]],days[-1]),r)
        self.assertEqual(review.candle_shapes(bars+[dict(bars[-1],date='2026-12-07',close=1)],days[-1]),r)
        self.assertEqual(review.candle_shapes(bars+[dict(bars[-1],close=116)],days[-1])['status'],'unavailable')
        self.assertEqual(review.candle_shapes(bars[:2]+bars[3:],days[-1])['status'],'unavailable')
        self.assertEqual(review.candle_shapes(bars[:-1]+[dict(bars[-1],volume=-1)],days[-1])['status'],'unavailable')

    def test_live_pattern_refresh_uses_saved_bars_only(self):
        bars=[dict(date='2026-12-03',open=100,high=105,low=99,close=104,volume=10000),
              dict(date='2026-12-04',open=104,high=110,low=103,close=109,volume=10000)]
        data={'asOf':'2026-12-04','candidates':[{'code':'1234','close':109,
             'candleAnalysis':{'asOf':'2026-12-04','recentBars':bars,'technicalEvidence':{'asOf':'2026-12-04'}}},
             {'code':'2345','close':100,'ohlcvEvidence':bars}]}
        updater.refresh_live_candle_coverage(data)
        a,b=data['candidates']
        self.assertEqual(len(a['candleAnalysis']['patternCoverage']),57)
        self.assertEqual(a['candleAnalysis']['analysisBasis'],'saved-reference-day-bars')
        self.assertEqual(a['candleAnalysis']['technicalEvidence']['asOf'],'2026-12-04')
        self.assertEqual(b['candleAnalysis']['status'],'unavailable')

    def test_earnings_review_period_source_and_cutoff(self):
        row=dict(earningsVerified=True,verifiedOn='2026-12-06',
                 earningsReviewSource='https://example.com/ir',earningsReviewStart='2026-12-07',
                 earningsReviewEnd='2026-12-11',earningsReviewBasis='manual_official_ir')
        self.assertTrue(review.earnings_review_complete(row,'2026-12-04','2026-12-06'))
        self.assertFalse(review.earnings_review_complete(dict(row,earningsReviewEnd='2026-12-10'),'2026-12-04','2026-12-06'))
        self.assertFalse(review.earnings_review_complete(dict(row,earningsReviewSource='http://example.com'),'2026-12-04','2026-12-06'))
        self.assertFalse(review.earnings_review_complete(row,'2026-12-04','2026-12-05'))

    def test_research_performance_no_future_evidence_or_legacy_backfill(self):
        row=dict(code='1234',grossProfit100=1200,
                 candleAnalysis={'asOf':'2026-12-04','status':'observed','patterns':[{'name':'赤三兵'}]},
                 strategyEvidence={'asOf':'2026-12-07','items':[{'key':'keith','status':'observed'}]})
        report=dict(asOf='2026-12-04',selectionMode='pretrade_locked',complete=True,
                    learningEligible=True,expectedCount=1,lockedCodes=['1234'],picks=[row])
        data=review.research_performance([report,dict(report,learningEligible=False),report])
        self.assertEqual(data['trades'],1)
        self.assertEqual(data['completeWeeks'],1)
        self.assertEqual(data['skippedInvalidReports'],1)
        groups={(x['kind'],x['key'],x['state']):x for x in data['groups']}
        self.assertEqual(groups[('pattern','赤三兵','matched')]['meanProfit100'],1200)
        self.assertEqual(groups[('pattern','赤三兵','matched')]['sampleStatus'],'insufficient')
        self.assertNotIn(('pattern','陽の抱き線','not_matched'),groups)
        self.assertIn(('methodEvidence','keith','unavailable'),groups)
        self.assertNotIn(('methodEvidence','keith','observed'),groups)

    def test_independent_performance_export_preserves_learning_and_locks(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); (root/'reports').mkdir()
            asof='2026-12-04'
            lock=dict(asOf=asof,selectionMode='pretrade_locked',pickedCodes=['1234'],
                      tradeMonday='2026-12-07',tradeFriday='2026-12-11')
            report=dict(asOf=asof,selectionMode='pretrade_locked',complete=True,learningEligible=True,
                        expectedCount=1,lockedCodes=['1234'],tradeMonday=lock['tradeMonday'],tradeFriday=lock['tradeFriday'],
                        picks=[dict(code='1234',mondayOpen=100,fridayClose=110,grossProfit100=1000,
                                    selectionCreditBuy=500,selectionCreditSell=100,researchRisk={'estimatedRR':2.5})])
            review.write_json(root/'sunday_picks.json',{'weeks':[lock]})
            review.write_json(root/'reports/index.json',{'reports':[{'asOf':asof,'reportPath':f'reports/{asof}.json'}]})
            review.write_json(root/f'reports/{asof}.json',report)
            review.write_json(root/'learning.json',{'weights':{'test':2}})
            paths=[root/'learning.json',root/'sunday_picks.json',root/f'reports/{asof}.json']
            before=[p.read_bytes() for p in paths]
            result=review.export_performance(root)
            self.assertEqual(result['performance']['grossProfit100Total'],1000)
            self.assertEqual(result['includedWeeks'],[asof])
            self.assertEqual([p.read_bytes() for p in paths],before)
            saved=(root/'performance.json').read_bytes()
            report['lockedCodes']=['9999']
            review.write_json(root/f'reports/{asof}.json',report)
            with self.assertRaises(ValueError):
                review.export_performance(root)
            self.assertEqual((root/'performance.json').read_bytes(),saved)

    def test_treasury_yields_dates_basis_points_and_retention(self):
        from treasury_yields import refresh_treasury,parse_yields
        from datetime import date,datetime
        def xml(rows):
            body=''.join(f'<m:properties><d:NEW_DATE>{d}T00:00:00</d:NEW_DATE><d:BC_2YEAR>{a}</d:BC_2YEAR><d:BC_10YEAR>{b}</d:BC_10YEAR></m:properties>' for d,a,b in rows)
            return ('<feed xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">'+body+'</feed>').encode()
        dates=[('2026-12-07','3.50','4.20'),('2026-12-08','3.55','4.18'),('2026-12-09','9','9')]
        now=datetime(2026,12,9,5,42,tzinfo=updater.JST)
        data={}
        result=refresh_treasury(data,now,lambda m:xml(dates if m=='202612' else []))
        self.assertEqual(result['status'],'retrieved')
        self.assertEqual(result['asOf'],'2026-12-08')
        self.assertEqual(result['changeBp'],{'2y':5.0,'10y':-2.0})
        self.assertEqual(result['spread10y2yBp'],63.0)
        def fail(m):raise RuntimeError('fixture')
        result=refresh_treasury(data,now,fail)
        self.assertEqual(result['status'],'failed')
        self.assertEqual(result['values'],{'2y':3.55,'10y':4.18})
        self.assertEqual(result['asOf'],'2026-12-08')
        with self.assertRaises(ValueError):
            parse_yields(xml(dates+[('2026-12-08','3.56','4.18')]),date(2026,12,8))

    def test_bounded_slot_recovery_and_exact_log(self):
        from operations_health import record_refresh,recovery_needed
        now=datetime(2026,12,9,13,15,tzinfo=updater.JST)
        data={}
        self.assertEqual(recovery_needed(data,'15 4 * * *',now),'12:00')
        self.assertIsNone(recovery_needed(data,'15 4 * * *',now.replace(hour=16)))
        audit=dict(startedAt=now.isoformat(),finishedAt=now.isoformat(),trigger='schedule',schedule='15 4 * * *')
        record_refresh(data,audit,'12:00')
        self.assertIn('recovery',data['slotExecutionLog']['2026-12-09 12:00'])
        self.assertNotIn('scheduled',data['slotExecutionLog']['2026-12-09 12:00'])
        self.assertIsNone(recovery_needed(data,'15 4 * * *',now))
        old=dict(audit,startedAt=now.replace(hour=5).isoformat(),schedule='0 3 * * *')
        record_refresh(data,old)
        self.assertNotIn('scheduled',data['slotExecutionLog']['2026-12-09 12:00'])
        record_refresh(data,dict(audit,schedule='0 3 * * *'))
        self.assertIn('scheduled',data['slotExecutionLog']['2026-12-09 12:00'])

    def test_partial_refresh_recovery_is_bounded(self):
        from operations_health import record_refresh, recovery_needed, retryable_stages
        now=datetime(2026,12,9,13,15,tzinfo=updater.JST)
        data={'refreshStages': {
            'quotes': {'status':'partial','failedCount':1},
            'credit': {'status':'license_required','failedCount':0},
            'earnings': {'status':'completed_unverified','failedCount':0}},
            'treasuryYields': {'status':'failed'}}
        self.assertEqual(retryable_stages(data),['quotes','treasuryYields'])
        audit=dict(startedAt=now.replace(hour=12,minute=0).isoformat(),
                   finishedAt=now.replace(hour=12,minute=1).isoformat(),
                   trigger='schedule',schedule='0 3 * * *',
                   retryableStages=retryable_stages(data))
        record_refresh(data,audit)
        self.assertEqual(recovery_needed(data,'15 4 * * *',now),'12:00')
        self.assertIsNone(recovery_needed(data,'15 4 * * *',now.replace(hour=16)))
        self.assertIsNone(recovery_needed(data,'25 10 * * *',now))
        record_refresh(data,dict(audit,startedAt=now.isoformat(),
                       finishedAt=now.isoformat(),schedule='15 4 * * *'),'12:00')
        self.assertIsNone(recovery_needed(data,'15 4 * * *',now))

    def test_permission_block_does_not_trigger_retry(self):
        from operations_health import record_refresh, recovery_needed, retryable_stages
        now=datetime(2026,12,9,13,15,tzinfo=updater.JST)
        data={'refreshStages': {'credit': {'status':'license_required'},
                               'quotes': {'status':'retrieved','failedCount':0}}}
        self.assertEqual(retryable_stages(data),[])
        record_refresh(data,dict(startedAt=now.isoformat(),finishedAt=now.isoformat(),
                       trigger='schedule',schedule='0 3 * * *',retryableStages=[]))
        self.assertIsNone(recovery_needed(data,'15 4 * * *',now))

    def test_late_schedule_preserves_rejected_evidence(self):
        from operations_health import record_refresh, recovery_needed
        now=datetime(2026,12,10,0,37,tzinfo=updater.JST)
        data={}
        audit=dict(startedAt=now.isoformat(),finishedAt=now.isoformat(),
                   trigger='schedule',schedule='0 3 * * *',runId='123')
        record_refresh(data,audit)
        self.assertFalse(data.get('slotExecutionLog'))
        evidence=data['outOfWindowRefreshLog']['123 12:00 scheduled']
        self.assertEqual(evidence['reason'],'outside_same_day_window')
        self.assertIsNone(evidence['intendedDate'])
        self.assertEqual(recovery_needed(data,'15 4 * * *',
                         now.replace(hour=13,minute=15)),'12:00')
        record_refresh(data,audit)
        self.assertEqual(len(data['outOfWindowRefreshLog']),1)

    def test_secondary_watchdog_respects_existing_recovery(self):
        from operations_health import record_refresh, recovery_needed
        for cron, slot, hour, minute in [('43 4 * * *','12:00',13,43),
                                         ('47 10 * * *','18:00',19,47)]:
            now=datetime(2026,12,10,hour,minute,tzinfo=updater.JST)
            data={}
            self.assertEqual(recovery_needed(data,cron,now),slot)
            audit=dict(startedAt=now.isoformat(),finishedAt=now.isoformat(),
                       trigger='schedule',schedule=cron,status='completed')
            record_refresh(data,audit,slot)
            self.assertIsNone(recovery_needed(data,cron,now))
            self.assertIsNone(recovery_needed({},cron,now.replace(hour=hour+2)))

    def test_reject_backdated_freeze(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(review,'SUNDAY_PICKS',Path(folder)/'sunday.json'):
                with self.assertRaisesRegex(ValueError,'事後固定'):
                    review.freeze({'asOf':'2026-12-04','candidates':[]},today='2026-12-06',
                                  clock=datetime(2026,12,9,21,tzinfo=review.JST))
                self.assertFalse(review.SUNDAY_PICKS.exists())

    def test_private_earnings_export_only_positive_dated_reports(self):
        from personal_jquants import scheduled_earnings_rows
        rows=[{'Code':'12340','PubDate':'2026-12-08','SchDate':'2026-12-10'},
              {'Code':'12340','PubDate':'2026-12-08','SchDate':'2026-12-11'},
              {'Code':'23450','PubDate':'2026-12-08','SchDate':''}]
        result=scheduled_earnings_rows(rows,'2026-12-09','2026-12-11','2026-12-09')
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['earningsDate'],'2026-12-10')
        self.assertEqual(result[0]['checkedStatus'],'scheduled')
        self.assertEqual(scheduled_earnings_rows([],'2026-12-09','2026-12-11','2026-12-09'),[])
        with self.assertRaises(ValueError):
            scheduled_earnings_rows([dict(rows[0],PubDate='2026-12-10')],
                                   '2026-12-09','2026-12-11','2026-12-09')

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
        self.assertFalse(review.confirmed_candidate(row, '2026-12-04'))
        row.update(earningsReviewSource='https://example.com/ir',earningsReviewStart='2026-12-07',
                   earningsReviewEnd='2026-12-11',earningsReviewBasis='manual_official_ir')
        self.assertTrue(review.confirmed_candidate(row, '2026-12-04'))
        row['volumeProfile']['resistance'] = 110
        self.assertFalse(review.confirmed_candidate(row, '2026-12-04'))



class RankingRecoveryTests(unittest.TestCase):
    def now(self, day=21, hour=18):
        return datetime(2026,12,day,hour,tzinfo=updater.JST)

    def test_friday_publication_cutoff(self):
        self.assertEqual(updater.expected_ranking_date(self.now(18,18)),'2026-12-11')
        self.assertEqual(updater.expected_ranking_date(self.now(18,21)),'2026-12-18')
        self.assertEqual(updater.expected_ranking_date(self.now()),'2026-12-18')

    def test_blocked_records_reason_without_contact_or_replacing_ranking(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'data.json'
            before={'asOf':'2026-12-04','candidates':[{'code':'1234'}]}
            path.write_text(json.dumps(before))
            with patch.object(updater,'DATA',path), patch.dict('os.environ',{'TRADERS_REPUBLICATION_AUTHORIZED':''}), patch.object(updater,'friday_update') as attempt:
                result=updater.ranking_refresh_if_needed(self.now())
                self.assertEqual(result['status'],'license_required')
                self.assertEqual(result['expectedAsOf'],'2026-12-18')
                self.assertEqual(updater.ranking_refresh_if_needed(self.now()),result)
                attempt.assert_not_called()
                saved=json.loads(path.read_text())
                self.assertEqual(saved['candidates'],before['candidates'])
                self.assertEqual(saved['asOf'],before['asOf'])

    def test_retry_after_three_hours_and_right_away_after_permission(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'data.json'
            path.write_text(json.dumps({'asOf':'2026-12-04','candidates':[]}))
            with patch.object(updater,'DATA',path), patch.object(updater,'friday_update',side_effect=ValueError('network fixture')) as attempt:
                with patch.dict('os.environ',{'TRADERS_REPUBLICATION_AUTHORIZED':''}):
                    updater.ranking_refresh_if_needed(self.now(hour=12))
                with patch.dict('os.environ',{'TRADERS_REPUBLICATION_AUTHORIZED':'true'}):
                    self.assertEqual(updater.ranking_refresh_if_needed(self.now(hour=12))['status'],'failed')
                    updater.ranking_refresh_if_needed(self.now(hour=13))
                    self.assertEqual(attempt.call_count,1)
                    updater.ranking_refresh_if_needed(self.now(hour=15))
                    self.assertEqual(attempt.call_count,2)
                    self.assertEqual(json.loads(path.read_text())['asOf'],'2026-12-04')

    def test_market_fallback_when_all_page_fails(self):
        row=lambda code, market:{'code':code,'market':market,'close':1000,'gainPct':8}
        pages=[ValueError('unavailable'),('2026-12-18',[row('1234','P')]),
               ('2026-12-11',[row('2345','S')]),('2026-12-18',[row('3456','G')])]
        with patch.dict('os.environ',{'TRADERS_REPUBLICATION_AUTHORIZED':'true'}),patch.object(updater,'parse_ranking',side_effect=pages):
            coverage={}
            date,rows=updater.fetch_weekly_universe(coverage,lambda url:'fixture',expected_asof='2026-12-18')
            self.assertEqual(date,'2026-12-18')
            self.assertEqual([s['code'] for s in rows],['1234','3456'])
            self.assertEqual(coverage['pages'][2]['status'],'failed')

    def test_valid_ranking_without_candidates_is_saved_before_enrichment(self):
        with tempfile.TemporaryDirectory() as folder:
            d=Path(folder)/'data.json';a=Path(folder)/'archive.json'
            d.write_text(json.dumps({'asOf':'2026-12-04','candidates':[]}))
            row={'code':'1234','close':200,'gainPct':40,'market':'P'}
            with patch.object(updater,'DATA',d),patch.object(updater,'ARCHIVE',a),patch.object(updater,'fetch_weekly_universe',return_value=('2026-12-18',[row])),patch.object(updater,'maybe_price_history') as tech:
                updater.friday_update(self.now())
                self.assertEqual(json.loads(d.read_text())['asOf'],'2026-12-18')
                self.assertEqual(json.loads(a.read_text())[0]['asOf'],'2026-12-04')
                tech.assert_not_called()

    def test_batch_rotates_unattempted_candidates(self):
        rows=[{'code':str(i),'technicalCheckedAt':'2026-12-20T20:00:00+09:00'} for i in range(40)]+[{'code':'9999'}]
        self.assertEqual(updater.technical_batch(rows,'2026-12-18',1)[0]['code'],'9999')

if __name__ == '__main__':
    unittest.main()
