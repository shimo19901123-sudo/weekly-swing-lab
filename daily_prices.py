"""WEEKLY SWING LAB: daily personal-use OHLCV enrichment.

Best-effort unofficial yfinance source; does NOT certify investment decisions,
credit balances, or earnings. Does not alter the weekly ranking percentage.
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from update_data import estimate_volume_profile, week_dates
from weekly_review import candle_shapes
from strategy_evidence import analyze_ohlcv, evidence

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data.json'
JST = ZoneInfo('Asia/Tokyo')
PERIODS = (5, 25, 75, 100, 200, 250, 300)


def positive(x):
    try:
        return math.isfinite(float(x)) and float(x) > 0
    except (TypeError, ValueError):
        return False


def normalize_dates(df):
    dates = (df.index.tz_convert(JST).strftime('%Y-%m-%d')
             if getattr(df.index, 'tz', None) is not None
             else df.index.strftime('%Y-%m-%d'))
    df = df.copy()
    df['_date'] = dates
    return df[~df['_date'].duplicated(keep='last')].sort_values('_date')


def enrich_one(stock, asof, today, history_fn=None, trade_dates=None, relaxed=False, completed_through=None):
    """Fill only verified OHLC dates; keep stale/missing values conspicuous."""
    code = str(stock.get('code', ''))
    if not ((3 if relaxed else 5) <= float(stock.get('gainPct', -999)) <= (25 if relaxed else 12)
            and int(stock.get('volumeDay', 0)) >= 10000
            and positive(stock.get('close'))
            and float(stock.get('close')) >= 250
            and float(stock.get('turnoverThousand', 0)) >= 50000):
        return False
    if history_fn is None:
        import yfinance as yf
        def history_fn(symbol):
            try:
                frame=yf.Ticker(symbol).history(period='2y', interval='1d', auto_adjust=False, actions=False)
            except Exception:
                frame=None
            if frame is not None and not frame.empty:
                dates=normalize_dates(frame)['_date']
                if str(dates.iloc[-1]) >= min(today,(trade_dates or week_dates(asof))[1]):
                    return frame
            try:
                other=yf.download(symbol,period='2y',interval='1d',auto_adjust=False,actions=False,progress=False,threads=False)
                if other is not None and not other.empty:
                    if getattr(other.columns,'nlevels',1)>1:
                        other.columns=other.columns.get_level_values(0)
                    if frame is None or frame.empty or normalize_dates(other)['_date'].iloc[-1]>=normalize_dates(frame)['_date'].iloc[-1]:
                        return other
            except Exception:
                pass
            return frame
    df = history_fn(f'{code}.T')
    if df is None or df.empty:
        raise ValueError('OHLCV empty')
    df = normalize_dates(df.dropna(subset=['Open', 'High', 'Low', 'Close', 'Volume']))
    changed = False
    cutoff = df.loc[df['_date'] <= asof]
    if (len(cutoff) >= 27 and str(cutoff.iloc[-1]['_date']) == asof
            and abs(float(cutoff.iloc[-1]['Close'])-float(stock['close'])) <= 0.01):
        closes = cutoff['Close'].astype(float)
        volumes = cutoff['Volume'].astype(float)
        tech = {'priceAsOf': asof,
                'priceSource': 'Yahoo Finance via yfinance (非公式・要照合)'}
        last=cutoff.iloc[-1]
        if all(math.isfinite(float(last[k])) for k in ('Low','Volume')) and float(last['Low'])>0 and float(last['Volume'])>=0:
            vol=int(last['Volume'])
            floor=math.floor(float(last['Low'])*vol/1000)
            tech.update(volumeDay=vol,volumeDayAsOf=asof,turnoverThousand=floor,
                        turnoverBasis='daily-low-times-volume-lower-bound',
                        dailyLiquidityVerified=vol>=10000 and floor>=50000 and float(stock['close'])>=250)
        for period in PERIODS:
            if len(closes) >= period:
                v = float(closes.iloc[-period:].mean())
                if math.isfinite(v):
                    tech[f'ma{period}'] = round(v, 2)
        delta = closes.diff()
        ups = delta.clip(lower=0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        downs = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        up, down = float(ups.iloc[-1]), float(downs.iloc[-1])
        if math.isfinite(up) and math.isfinite(down):
            tech['rsi'] = round(100 if down == 0 and up > 0 else
                                50 if down == 0 else 100 - 100/(1 + up/down), 1)
        if len(volumes) >= 21:
            base = float(volumes.iloc[-21:-1].mean())
            if base > 0:
                tech['volumeRatio'] = round(float(volumes.iloc[-1])/base, 2)
        bars = [dict(date=d, open=o, high=h, low=l, close=c, volume=v)
                for d,o,h,l,c,v in cutoff[['_date','Open','High','Low','Close','Volume']].tail(305).itertuples(index=False,name=None)]
        candle = candle_shapes(bars[-65:], asof)
        tech['candleAnalysis'] = candle
        tech['technicalEvidence'] = analyze_ohlcv(bars, asof, candle)
        tech['strategyEvidence'] = evidence({**stock, **tech}, asof)
        vp = estimate_volume_profile(cutoff, float(closes.iloc[-1]))
        if vp:
            tech['volumeProfile'] = vp
        if any(stock.get(k) != v for k, v in tech.items()):
            stock.update(tech)
            changed = True

    mon, fri = trade_dates or week_dates(asof)
    latest_allowed = min(today, fri)
    if latest_allowed >= mon:
        week = df.loc[(df['_date'] >= mon) & (df['_date'] <= latest_allowed)]
        monday = week.loc[week['_date'] == mon]
        # On a holiday week, use the first session set in the weekly data.
        if not monday.empty:
            opening = float(monday.iloc[0]['Open'])
            if positive(opening):
                v = round(opening, 2)
                if stock.get('mondayOpen') != v or stock.get('mondayOpenDate') != mon:
                    stock.update(mondayOpen=v, mondayOpenDate=mon)
                    changed = True
        completed_week = week if completed_through is None else week.loc[week['_date'] <= completed_through]
        if not completed_week.empty:
            last = completed_week.iloc[-1]
            day, closing = str(last['_date']), float(last['Close'])
            if positive(closing):
                v = round(closing, 2)
                if day >= (stock.get('latestCloseDate') or '') and (stock.get('latestClose') != v or stock.get('latestCloseDate') != day):
                    stock.update(latestClose=v, latestCloseDate=day)
                    changed = True
                if day == fri and stock.get('fridayClose') != v:
                    stock['fridayClose'] = v
                    changed = True
    return changed


def main():
    raw = json.loads(DATA.read_text(encoding='utf-8'))
    asof = str(raw['asOf'])
    datetime.fromisoformat(asof)
    now = datetime.now(JST)
    today = now.date().isoformat()
    completed_through = today if now.time() >= time(15, 30) else (now.date() - timedelta(days=1)).isoformat()
    trade_dates = (raw.get('tradeMonday'), raw.get('tradeFriday'))
    eligible = [s for s in raw['candidates']
                if (3 if raw.get('gainFallbackEnabled') else 5) <= float(s.get('gainPct', -999)) <= (25 if raw.get('gainFallbackEnabled') else 12)
                and int(s.get('volumeDay', 0)) >= 10000
                and positive(s.get('close')) and float(s['close']) >= 250
                and float(s.get('turnoverThousand', 0)) >= 50000]
    # Locked weekly picks are prioritized, even when outside the top-25
    # gain ranking. This does not change selection, scores or order criteria.
    picked_codes = set()
    for path in (ROOT / 'sunday_picks.json', ROOT / 'picks.json'):
        if not path.exists():
            continue
        try:
            snapshot = json.loads(path.read_text(encoding='utf-8'))
            for week in snapshot.get('weeks', []):
                if (week.get('asOf') == asof
                        and week.get('selectionMode') == 'pretrade_locked'):
                    picked_codes.update(str(code) for code in week.get('pickedCodes', []))
        except (OSError, ValueError, TypeError) as e:
            print(f'[WARN] ignored invalid pick snapshot {path.name}: {e}', file=sys.stderr)
    # Stable sorting keeps the original ranking order within each group.
    pool = sorted(eligible, key=lambda s: str(s.get('code', '')) not in picked_codes)[:25]
    succeeded = changed = 0
    for stock in pool:
        try:
            changed += int(enrich_one(stock, asof, today, trade_dates=trade_dates if all(trade_dates) else None, relaxed=bool(raw.get('gainFallbackEnabled')), completed_through=completed_through))
            succeeded += 1
        except Exception as e:
            print(f"[WARN] {stock.get('code')}: {e}", file=sys.stderr)
    if changed:
        raw['quotesCheckedAt'] = datetime.now(JST).strftime('%Y-%m-%d %H:%M JST')
        raw['quoteSource'] = 'Yahoo Finance via unofficial yfinance (best effort)'
        DATA.write_text(json.dumps(raw, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(f'[INFO] eligible={len(pool)} fetched={succeeded} changed={changed}')
    if pool and succeeded == 0:
        raise RuntimeError('All quote downloads failed; saved data was kept unchanged')


if __name__ == '__main__':
    main()
