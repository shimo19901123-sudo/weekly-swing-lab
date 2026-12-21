"""Weekly Swing Lab: public-data best-effort updater.

Sources: traders.co.jp ranking (Friday close); Yahoo via yfinance (OHLCV).
Margin/earnings clearance are deliberately NEVER auto-certified.
If a live source fails or is stale, do not publish guessed prices.
"""
from __future__ import annotations

from safe_json import atomic_json_write

import argparse
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from jpx_margin import refresh_margin
from jpx_shorts import refresh_shorts

ROOT = Path(__file__).parent
DATA = ROOT / "data.json"
ARCHIVE = ROOT / "archive.json"
RANK_URL = "https://www.traders.co.jp/market_jp/stock_ranking/price_up/week/all/all"
EARN_URL = "https://www.traders.co.jp/market_jp/earnings_calendar"
UA = {"User-Agent": "Mozilla/5.0 (compatible; WeeklySwingLab/0.1; research dashboard)", "Accept-Language": "ja-JP,ja;q=0.9"}
JST = ZoneInfo("Asia/Tokyo")


def fetch_html(url: str) -> str:
    r = requests.get(url, headers=UA, timeout=25)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or "utf-8"
    if len(r.content) < 3000:
        raise ValueError(f"Source too small: {url}")
    return r.text


def parse_ranking(html: str) -> tuple[str, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)
    # Select the date closest to the Japanese ranking heading when available.
    marker = re.search(r"表示条件[：:]\s*前週末比", text)
    focus = text[marker.end():marker.end()+300] if marker else text
    m = re.search(r"(20\d{2})[/\-](\d{1,2})[/\-](\d{1,2})\s+\d{1,2}:\d{2}", focus)
    if not m:
        raise ValueError("Could not verify the ranking as-of timestamp")
    asof = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    stocks, seen = [], set()
    for row in soup.select("tr"):
        cells = row.find_all(["td"], recursive=False)
        if len(cells) < 5:
            continue
        cell_text = [c.get_text(" ", strip=True) for c in cells]
        row_text = " ".join(cell_text)
        matched = re.search(r"\(([0-9]{4}|[0-9]{3}[A-Z])\s*/\s*東\s*([PSG])\)", row_text)
        if not matched:
            continue
        code,market = matched.groups()
        if code in seen:
            continue
        seen.add(code)
        idx = next((i for i,c in enumerate(cell_text) if code in c), None)
        if idx is None:
            continue
        name_text = cell_text[idx]
        name = re.sub(r"\s*\((?:[0-9]{4}|[0-9]{3}[A-Z])\s*/\s*東[PSG]\).*", "", name_text).strip()
        name = re.sub(r"\s+", " ", name)
        # The source columns are rank, name(code/market), price + change, pct, volume, traded value (thousand JPY).
        price_text = cell_text[idx+1] if len(cell_text) > idx+1 else ""
        pct_text = cell_text[idx+2] if len(cell_text) > idx+2 else ""
        volume_text = cell_text[idx+3] if len(cell_text) > idx+3 else ""
        turnover_text = cell_text[idx+4] if len(cell_text) > idx+4 else ""
        price_match = re.search(r"[\d,]+(?:\.\d+)?", price_text)
        pct_match = re.search(r"([+\-]?\d+(?:\.\d+)?)\s*%", pct_text)
        volume_match = re.search(r"[\d,]+", volume_text)
        turnover_match = re.search(r"[\d,]+", turnover_text)
        if not all((name,price_match,pct_match,volume_match,turnover_match)):
            continue
        price = float(price_match.group().replace(",", ""))
        pct = float(pct_match.group(1))
        volume = int(volume_match.group().replace(",", ""))
        turnover = int(turnover_match.group().replace(",", ""))
        if price<=0 or turnover<0 or pct < -100:
            continue
        stocks.append({"code": code, "name": name, "close": price, "gainPct": pct, "rankingTurnoverThousand": turnover, "rankingVolume": volume, "market": market})
    if len(stocks)<10:
        raise ValueError(f"Only {len(stocks)} rows extracted; likely source changed")
    return asof,stocks


def fetch_weekly_universe(coverage=None, fetcher=None, expected_asof=None):
    """Try every licensed market independently; never mix dates or conflicting rows."""
    if os.environ.get('TRADERS_REPUBLICATION_AUTHORIZED') != 'true':
        raise PermissionError('Traders-web republication permission not confirmed: https://www.traders.co.jp/service/desclaimer')
    fetcher = fetcher or fetch_html
    coverage = coverage if coverage is not None else {}
    asof, seen = expected_asof, {}
    coverage.update(target=300, source=RANK_URL, preferredSourceStatus='Kabumap authorized feed unavailable', pages=[])
    for market, expected in (('all',None), ('tp','P'), ('ts','S'), ('tg','G')):
        url = RANK_URL if market=='all' else RANK_URL.replace('/week/all/all', '/week/'+market+'/all')
        item = {'market':market,'url':url}
        try:
            day, rows = parse_ranking(fetcher(url))
            item.update(asOf=day,count=len(rows))
            if (asof and day != asof) or (expected and any(row['market'] != expected for row in rows)):
                raise ValueError('Date or market mismatch')
            if any(row['code'] in seen and any(seen[row['code']][k] != row[k] for k in ('market','close','gainPct')) for row in rows):
                raise ValueError('Conflicting duplicate quote')
            asof = asof or day
            for row in rows:
                seen.setdefault(row['code'],row)
            item['status']='retrieved'
        except Exception as exc:
            item.update(status='failed',error=str(exc)[:180])
        coverage['pages'].append(item)
    stocks=sorted(seen.values(),key=lambda row: (-row['gainPct'],row['code']))[:300]
    coverage.update(count=len(stocks),shortfall=max(0,300-len(stocks)),
                    scope='union of retrieved market lists; not verified overall top 300')
    if not stocks:
        raise RuntimeError('No same-date ranking rows: '+ '; '.join(x['market']+': '+x.get('error','') for x in coverage['pages']))
    return asof, stocks


def estimate_volume_profile(df, last_close: float, bars: int = 120, bins: int = 22) -> dict:
    """Daily-OHLCV **approximation** only: spread each day's volume uniformly
    over its high-low interval. NOT exchange-executed volume at each price.
    """
    import math

    recent = df.tail(bars)
    if len(recent) < 25:
        return {}
    lows = recent['Low'].astype(float)
    highs = recent['High'].astype(float)
    volumes = recent['Volume'].astype(float)
    floor = float(lows.min())
    ceiling = float(highs.max())
    if not math.isfinite(floor) or not math.isfinite(ceiling) or ceiling <= floor:
        return {}
    width = (ceiling - floor) / bins
    distributed = [0.0] * bins
    for low, high, vol in zip(lows, highs, volumes):
        low, high, vol = float(low), float(high), float(vol)
        if not all(math.isfinite(v) for v in (low, high, vol)) or vol <= 0:
            continue
        if high <= low:
            ix = min(bins - 1, max(0, int((low - floor) / width)))
            distributed[ix] += vol
            continue
        for i in range(bins):
            left = floor + width * i
            right = left + width
            overlap = max(0.0, min(high, right) - max(low, left))
            if overlap > 0:
                distributed[i] += vol * overlap / (high - low)
    result_bins = [
        {'low': round(floor + width * i, 2),
         'high': round(floor + width * (i + 1), 2),
         'volume': int(round(distributed[i]))}
        for i in range(bins)
    ]
    if max(distributed) <= 0:
        return {}
    centers = [floor + width * (i + .5) for i in range(bins)]
    max_vol = max(distributed)
    peak_index = max(range(bins), key=lambda i: distributed[i])
    # Strongest estimated dense bands above/below last close; these are NOT verified floors/ceilings.
    below = [i for i in range(bins) if centers[i] < last_close and distributed[i] >= .45 * max_vol]
    above = [i for i in range(bins) if centers[i] > last_close and distributed[i] >= .45 * max_vol]
    support = max(below, key=lambda i: distributed[i]) if below else None
    resistance = max(above, key=lambda i: distributed[i]) if above else None
    return {
        'method': 'daily-high-low-uniform-estimate', 'periodBars': len(recent),
        'poc': round(centers[peak_index], 2),
        'support': round(centers[support], 2) if support is not None else None,
        'resistance': round(centers[resistance], 2) if resistance is not None else None,
        'bins': result_bins,
    }


def maybe_price_history(code: str, until: str):
    import yfinance as yf
    import math

    ticker = yf.Ticker(f"{code}.T")
    # 300-day MA needs more than a year's daily candles.
    df = ticker.history(period="2y", interval="1d", auto_adjust=False, actions=False)
    if df.empty:
        return {}
    dates = df.index.tz_convert(JST).strftime("%Y-%m-%d") if df.index.tz is not None else df.index.strftime("%Y-%m-%d")
    df = df.assign(_date=dates)
    prior = df.loc[df._date <= until].copy()
    if len(prior) < 27:
        return {}
    last = prior.iloc[-1]
    if last["_date"] != until:
        return {}
    close = prior["Close"].astype(float)
    volumes = prior["Volume"].astype(float)
    delta = close.diff()
    avgup = delta.clip(lower=0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    avgdown = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    down = float(avgdown.iloc[-1])
    up = float(avgup.iloc[-1])
    rsi = 100.0 if down == 0 and up > 0 else (50.0 if down == 0 else 100 - 100/(1+up/down))
    result = {
        'rsi': round(rsi, 1),
        'volumeRatio': round(float(volumes.iloc[-1]/volumes.iloc[-21:-1].mean()), 2) if volumes.iloc[-21:-1].mean() > 0 else None,
        'volumeAvg20': int(round(float(volumes.iloc[-20:].mean()))),
        'priceAsOf': until,
        'volumeDay': int(last['Volume']),
        'volumeDayAsOf': until,
        'turnoverEstimateThousand': round(float(last['Close'])*float(last['Volume'])/1000),
        'turnoverThousand': math.floor(float(last['Low'])*float(last['Volume'])/1000),
        'turnoverBasis': 'daily-low-times-volume-lower-bound',
        'turnoverEstimateMethod': 'close times daily volume; not actual traded value',
        'priceSource': 'Yahoo Finance via yfinance / auto, cross-check recommended',
    }
    for period in (5, 25, 75, 100, 200, 250, 300):
        if len(close) >= period:
            value = float(close.iloc[-period:].mean())
            if math.isfinite(value):
                result[f'ma{period}'] = round(value, 2)
    # Bollinger bands and reproducible daily-bar evidence; no automatic pattern certification.
    window = close.tail(20)
    mean, sd = float(window.mean()), float(window.std(ddof=0))
    result['bollinger20'] = {'middle': round(mean, 2), 'upper3': round(mean+3*sd, 2), 'lower3': round(mean-3*sd, 2)}
    result['ohlcvEvidence'] = [
        {'date': str(row['_date']), **{k.lower(): float(row[k]) for k in ('Open','High','Low','Close','Volume')}}
        for _, row in prior.tail(65).iterrows()
        if all(math.isfinite(float(row[k])) for k in ('Open','High','Low','Close','Volume'))
    ]
    # Confirmed local pivots require two completed bars on each side.
    bars = result['ohlcvEvidence']
    highs, lows = [], []
    for i in range(2, len(bars)-2):
        b = bars[i]
        neighbors = bars[i-2:i] + bars[i+1:i+3]
        if all(b['high'] > n['high'] for n in neighbors):
            highs.append({'date': b['date'], 'price': b['high']})
        if all(b['low'] < n['low'] for n in neighbors):
            lows.append({'date': b['date'], 'price': b['low']})
    trend = 'unconfirmed'
    if len(highs)>=2 and len(lows)>=2:
        if highs[-1]['price']>highs[-2]['price'] and lows[-1]['price']>lows[-2]['price']:
            trend = 'higher-highs-higher-lows'
        elif highs[-1]['price']<highs[-2]['price'] and lows[-1]['price']<lows[-2]['price']:
            trend = 'lower-highs-lower-lows'
        else:
            trend = 'mixed'
    result['dowEvidence'] = {'method':'strict-five-bar-pivots','highs':highs[-4:],'lows':lows[-4:],'trend':trend}
    result['nWaveEvidence'] = {'status':'unconfirmed'}
    if len(lows)>=2 and highs:
        l1,l2 = lows[-2:]
        between = [h for h in highs if l1['date']<h['date']<l2['date']]
        if between and l2['price']>l1['price']:
            peak = max(between,key=lambda h:h['price'])
            if peak['price']>l2['price']:
                result['nWaveEvidence'] = {'status':'breakout' if float(last['Close'])>peak['price'] else 'pullback-watch','firstLow':l1,'peak':peak,'secondLow':l2}
    result['maSlopes5'] = {}
    for period in (5,25,75,100,200,250,300):
        if len(close) >= period+5:
            result['maSlopes5'][str(period)] = round(float(close.tail(period).mean()-close.iloc[-period-5:-5].mean()), 4)
    profile = estimate_volume_profile(prior, float(last['Close']))
    if profile:
        result['volumeProfile'] = profile
    return {k:v for k,v in result.items() if not isinstance(v, float) or math.isfinite(v)}


def week_dates(asof: str):
    d=datetime.fromisoformat(asof).date()
    days=(7-d.weekday())%7
    if days==0:days=7
    mon=d+timedelta(days=days)
    return mon.isoformat(),(mon+timedelta(days=4)).isoformat()


def add_sim_history(stocks:list[dict], asof:str, max_tickers=5):
    """Best-effort historical actual OHLC, only when both target dates have passed."""
    now=datetime.now(JST).date()
    mon,fri=week_dates(asof)
    if now < datetime.fromisoformat(fri).date():
        return
    import yfinance as yf
    for s in stocks[:max_tickers]:
        try:
            df=yf.Ticker(f"{s['code']}.T").history(start=mon,end=(datetime.fromisoformat(fri)+timedelta(days=1)).date().isoformat(),interval="1d",auto_adjust=False,actions=False)
            if df.empty:continue
            dd=df.index.tz_convert(JST).strftime('%Y-%m-%d') if df.index.tz is not None else df.index.strftime('%Y-%m-%d')
            dmap={str(d):i for i,d in enumerate(dd)}
            if mon in dmap and fri in dmap:
                opening=float(df.iloc[dmap[mon]]['Open'])
                closing=float(df.iloc[dmap[fri]]['Close'])
                if all(math.isfinite(p) and p>0 for p in (opening,closing)):
                    s['mondayOpen']=round(opening,2)
                    s['fridayClose']=round(closing,2)
        except Exception as exc:
            print(f"[WARN] OHLC for {s['code']}: {exc}",file=sys.stderr)


def enrich_earnings(stocks):
    """Flag positively identified announcements ONLY; never treat missing as confirmation."""
    if os.environ.get('TRADERS_REPUBLICATION_AUTHORIZED') != 'true':
        print('[INFO] Traders earnings publication permission not confirmed; keeping existing evidence')
        return
    try:
        soup=BeautifulSoup(fetch_html(EARN_URL),'html.parser')
        for r in soup.select('tr'):
            t=r.get_text(' ',strip=True)
            date=re.search(r'(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)',t)
            code=re.search(r'\(([0-9]{4}|[0-9]{3}[A-Z])/東[PSG]\)',t)
            if date and code:
                for s in stocks:
                    if s['code']==code.group(1):
                        year=datetime.now(JST).year
                        d=f'{year}-{int(date.group(1)):02d}-{int(date.group(2)):02d}'
                        s['earnings']=d
                        s['earningsSource']='Traders-web earnings calendar (partial listing); confirm company IR'
    except Exception as exc:
        print(f"[WARN] Earnings listing unavailable: {exc}",file=sys.stderr)


def enrich_sector_metadata(stocks, asof):
    """Retrieve Yahoo Finance sector classification; not a JPX 33-sector mapping."""
    import yfinance as yf
    for stock in stocks:
        stock['sectorMetadataStatus'] = 'not-attempted'
    for stock in stocks:
        stock['sectorMetadataCheckedAt'] = datetime.now(JST).isoformat()
        stock['sectorMetadataSource'] = 'https://finance.yahoo.com/quote/' + stock['code'] + '.T/'
        try:
            info = yf.Ticker(stock['code'] + '.T').get_info()
            sector = info.get('sector')
            industry = info.get('industry')
            if isinstance(sector, str) and sector.strip():
                stock['yahooSector'] = sector
                stock['yahooIndustry'] = industry if isinstance(industry, str) else None
                stock['sectorMetadataStatus'] = 'retrieved'
            else:
                stock['sectorMetadataStatus'] = 'missing'
        except Exception as exc:
            stock['sectorMetadataStatus'] = 'failed'
            print(f"[WARN] Sector metadata {stock['code']}: {exc}", file=sys.stderr)


def enrich_earnings_secondary(stocks, asof):
    """Yahoo calendar is supplementary evidence, never official IR clearance."""
    import yfinance as yf
    from datetime import date
    for stock in stocks:
        stock['earningsSecondaryStatus'] = 'not-attempted'
        stock['earningsSecondaryCheckedAt'] = datetime.now(JST).isoformat()
        stock['earningsSecondarySource'] = 'https://finance.yahoo.com/quote/' + stock['code'] + '.T/'
        try:
            calendar = yf.Ticker(stock['code'] + '.T').calendar
            raw = calendar.get('Earnings Date', []) if isinstance(calendar, dict) else []
            if not isinstance(raw, (list, tuple)):
                raw = [raw]
            dates = sorted({v.isoformat()[:10] for v in raw if isinstance(v, date)})
            if dates:
                stock['earningsSecondaryDates'] = dates
                stock['earningsSecondaryAsOf'] = datetime.now(JST).isoformat()
            stock['earningsSecondaryStatus'] = 'retrieved' if dates else 'missing'
        except Exception as exc:
            stock['earningsSecondaryStatus'] = 'failed'
            print(f"[WARN] Earnings calendar {stock['code']}: {exc}", file=sys.stderr)


def expected_ranking_date(now):
    # The provider's Friday ranking is scheduled for 20:20 JST; do not request
    # today's unfinished ranking before then. Holiday changes remain unverified.
    now=now.astimezone(JST)
    delta=(now.weekday()-4)%7
    if delta==0 and (now.hour,now.minute)<(20,20):
        delta=7
    return (now.date()-timedelta(days=delta)).isoformat()


def friday_update(now=None, coverage=None):
    now=now or datetime.now(JST)
    expected=expected_ranking_date(now)
    coverage={} if coverage is None else coverage
    asof,stocks=fetch_weekly_universe(coverage,expected_asof=expected)
    if asof!=expected:
        raise RuntimeError(f'Stale ranking {asof}; expected {expected} (no overwrite)')
    saved={}
    if DATA.exists():
        saved=json.loads(DATA.read_text())
        if saved.get('asOf','')>asof:
            raise RuntimeError('Refusing to overwrite a newer ranking')
        if saved.get('asOf')==asof:
            if len(stocks)<len(saved.get('candidates',[])):
                raise RuntimeError('New ranking coverage is smaller than saved same-date data; preserving previous rows')
            print(f'[INFO] Ranking {asof} already saved; refreshing enrichment')
            previous = {x['code']: x for x in saved.get('candidates', [])}
            # Same date and price only; a corrected close invalidates derived evidence.
            stocks=[{**(previous.get(x['code'],{}) if previous.get(x['code'],{}).get('close')==x['close'] and previous.get(x['code'],{}).get('gainPct')==x['gainPct'] else {}),**x} for x in stocks]
    # Save the verified ranking independently, even with zero eligible names.
    # Subsequent daily mode enriches bounded batches; one optional provider
    # must never prevent publication of the ranking itself.
    for stock in stocks:
        stock['dailyLiquidityVerified']=bool(stock.get('volumeDayAsOf')==asof and stock.get('volumeDay',0)>=10000 and stock.get('turnoverThousand',0)>=50000 and stock.get('close',0)>=250)
    out={"asOf":asof,"source":"traders.co.jp weekly ranking; Yahoo Finance charts where available", "sourceStatus":"automatic-partial","lastCheckedAt":now.strftime('%Y-%m-%d %H:%M JST'), "candidates":stocks,"gainFallbackEnabled":True,"rankingCoverageCount":len(stocks),"rankingCoverageTarget":300,"rankingCoverage":coverage,"rankingCoverageMinPct":min(s['gainPct'] for s in stocks)}
    # Preserve same-week quote/evidence metadata and cross-week operational logs.
    carry=saved if saved.get('asOf')==asof else {k:saved[k] for k in ('slotExecutionLog','outOfWindowRefreshLog','scheduledRefreshHistory') if k in saved}
    out={**carry,**out}
    if DATA.exists():
        old=json.loads(DATA.read_text())
        if old.get('asOf') != asof:
            hist=json.loads(ARCHIVE.read_text()) if ARCHIVE.exists() else []
            hist=[v for v in hist if v.get('asOf')!=old.get('asOf')]
            hist.insert(0,old)
            atomic_json_write(ARCHIVE,hist[:52])
    atomic_json_write(DATA,out)
    print(f'[OK] Friday ranking updated: {asof}, {len(stocks)} stocks')


def refresh_targets(stocks, limit=40):
    def tier(s):
        g=s.get('gainPct',0)
        return next((i for i,(lo,hi) in enumerate(((5,12),(5,15),(5,20),(3,25))) if lo<=g<=hi),4)
    return sorted((s for s in stocks if 3<=s.get('gainPct',0)<=25 and s.get('close',0)>=250),key=tier)[:limit]


def refresh_week_quotes(data, now=None, history_fn=None):
    """Refresh only dated quotes; never alter frozen picks or selection inputs."""
    now = now or datetime.now(JST)
    if history_fn is None:
        import yfinance as yf
        def history_fn(code, start, end):
            return yf.Ticker(code+'.T').history(start=start, end=end, interval='1d',
                auto_adjust=False, actions=False, timeout=12)
    import exchange_calendars as xcals
    mon, fri = week_dates(data['asOf'])
    sessions = xcals.get_calendar('XTKS').sessions_in_range(mon, fri)
    if len(sessions) == 0:
        return
    session_dates = [x.date().isoformat() for x in sessions]
    mon, fri = session_dates[0], session_dates[-1]
    today = now.date().isoformat()
    allowed = {d for d in session_dates if d < today or
               (d == today and (now.hour, now.minute) >= (16, 0))}
    data['quotesCheckedAt'] = now.isoformat()
    data['tradeMonday'], data['tradeFriday'] = mon, fri
    frozen = None
    for filename in ('sunday_picks.json', 'picks.json'):
        path = ROOT / filename
        if not path.exists():
            continue
        for week in json.loads(path.read_text(encoding='utf-8')).get('weeks', []):
            if week.get('asOf') == data['asOf'] and week.get('selectionMode') == 'pretrade_locked':
                frozen = week
                break
        if frozen is not None:
            break
    codes = set(map(str, frozen.get('pickedCodes', []))) if frozen else set()
    data['quoteSelectionStatus'] = 'pretrade_locked' if frozen is not None else 'not_locked'
    by_code = {str(s['code']): s for s in data['candidates']}
    # Separate quote records support fixed codes absent from the current ranking.
    records = data.setdefault('fixedQuoteRecords', {})
    wanted = list(dict.fromkeys(sorted(codes) + [
        str(s['code']) for s in refresh_targets(data['candidates'])]))
    if today < mon:
        return
    for code in wanted:
        stock = by_code.get(code)
        if stock is None:
            stock = records.setdefault(code, {})
        stock['latestQuoteCheckedAt'] = now.isoformat()
        try:
            bars = history_fn(code, mon, (datetime.fromisoformat(fri)+timedelta(days=1)).date().isoformat())
            if bars.empty:
                raise ValueError('No session bars')
            observed = []
            for idx, row in bars.iterrows():
                stamp = (idx.tz_convert(JST) if idx.tzinfo is not None else idx).date().isoformat()
                if stamp not in session_dates or stamp > today:
                    continue
                op, cl, vol = (float(row[k]) for k in ('Open', 'Close', 'Volume'))
                if not all(math.isfinite(x) for x in (op, cl, vol)) or min(op, cl) <= 0 or vol < 0:
                    continue
                observed.append((stamp, op, cl, vol))
            if not observed:
                raise ValueError('No valid session bars')
            for stamp, op, cl, vol in sorted(observed):
                if stamp == mon and not stock.get('mondayOpenDate'):
                    stock.update(mondayOpen=round(op, 2), mondayOpenDate=mon)
                if stamp >= stock.get('latestQuoteAsOf', ''):
                    stock.update(latestQuote=round(cl, 2), latestQuoteAsOf=stamp,
                                 latestQuoteVolume=int(vol), latestQuoteStatus='retrieved',
                                 latestQuoteIsIntraday=stamp not in allowed,
                                 latestQuoteSource='Yahoo Finance daily bar; delayed or preliminary')
                if stamp in allowed and stamp >= stock.get('latestCloseDate', ''):
                    stock.update(latestClose=round(cl, 2), latestCloseDate=stamp,
                                 priceSource='Yahoo Finance daily session bar')
                    if stamp == fri and not stock.get('fridayClose'):
                        stock['fridayClose'] = round(cl, 2)
        except Exception as exc:
            stock['latestQuoteStatus'] = 'failed'
            print(f"[WARN] Session quotes {code}: {exc}", file=sys.stderr)
        if code in codes:
            records[code] = {k: stock[k] for k in (
                'mondayOpen', 'mondayOpenDate', 'latestClose', 'latestCloseDate', 'fridayClose',
                'latestQuote', 'latestQuoteAsOf', 'latestQuoteVolume', 'latestQuoteStatus',
                'latestQuoteCheckedAt', 'latestQuoteIsIntraday', 'latestQuoteSource', 'priceSource'
            ) if k in stock}


def run_refresh_stage(data, key, action, rows=None, status_key=None):
    """One stage failure must not suppress independent data updates."""
    health=data.setdefault('refreshStages',{})
    old=health.get(key) or {}
    result={'checkedAt':datetime.now(JST).isoformat(),
            'lastSuccessAt':old.get('lastSuccessAt'),
            'consecutiveFailures':old.get('consecutiveFailures',0)}
    try:
        action()
        states=[row.get(status_key) for row in rows] if rows is not None and status_key else []
        result['attempted']=len(states)
        result['failedCount']=states.count('failed')
        result['retrievedCount']=sum(x in ('retrieved','no_new_disclosure') for x in states)
        result['otherCount']=len(states)-result['failedCount']-result['retrievedCount']
        if states and result['failedCount']==len(states):
            result['status']='failed'
        elif states and all(x=='license_required' for x in states):
            result['status']='license_required'
        elif states and result['retrievedCount']!=len(states):
            result['status']='partial'
        elif states:
            result['status']='retrieved'
        else:
            result['status']='completed_unverified'
        if result['status']=='retrieved':
            result['lastSuccessAt']=datetime.now(JST).isoformat()
        result['consecutiveFailures']=int(result['consecutiveFailures'] or 0)+1 if result['status']=='failed' else 0
    except Exception as exc:
        result.update(status='failed',error=type(exc).__name__,consecutiveFailures=int(result['consecutiveFailures'] or 0)+1)
        print(f'[WARN] Refresh stage {key}: {type(exc).__name__}',file=sys.stderr)
    health[key]=result
    return result


def refresh_live_candle_coverage(data):
    """Analyze saved reference-day evidence only; never write a selection snapshot."""
    from weekly_review import candle_shapes
    asof=data['asOf']
    for stock in data.get('candidates',[]):
        existing=stock.get('candleAnalysis') or {}
        if existing.get('asOf')==asof and existing.get('patternCoverageVersion')==1 and existing.get('status')=='observed':
            continue
        bars=stock.get('ohlcvEvidence')
        if not bars and existing.get('asOf')==asof:
            bars=existing.get('recentBars')
        if not bars:
            continue
        result=candle_shapes(bars,asof)
        last=result.get('latestCandle') or {}
        if result.get('status')=='observed' and abs(float(last['close'])-float(stock['close']))>0.01:
            result={'status':'unavailable','asOf':asof,'patterns':[],
                    'note':'ランキング終値と保存日足が一致しない','patternCoverageVersion':1}
        result['analysisBasis']='saved-reference-day-bars'
        result['analysisCheckedAt']=datetime.now(JST).isoformat()
        if existing.get('technicalEvidence'):
            result['technicalEvidence']=existing['technicalEvidence']
        stock['candleAnalysis']=result


def ranking_refresh_if_needed(now=None, force=False):
    """Keep ranking freshness separate from daily quotes. Never bypass licensing."""
    now=(now or datetime.now(JST)).astimezone(JST)
    expected=expected_ranking_date(now)
    saved=json.loads(DATA.read_text()) if DATA.exists() else {}
    previous=saved.get('rankingRefreshAudit') or {}
    coverage=saved.get('rankingCoverage') or {}
    failed_pages=any(x.get('status')!='retrieved' for x in coverage.get('pages',[]))
    permission=os.environ.get('TRADERS_REPUBLICATION_AUTHORIZED')=='true'
    fresh=saved.get('asOf')==expected and saved.get('sourceStatus')!='historical-reference'
    if permission and fresh and not failed_pages and not force and previous.get('expectedAsOf')==expected and previous.get('status') in ('retrieved','partial'):
        return previous or {'status':'retrieved' if len(saved.get('candidates',[]))>=300 else 'partial'}
    # Blocked sources are not contacted. Record once per week, then reconsider
    # automatically if the authorized configuration changes.
    if not permission and previous.get('status')=='license_required' and previous.get('expectedAsOf')==expected and not force:
        return previous
    if permission and not force and previous.get('expectedAsOf')==expected and previous.get('status') in ('failed','partial'):
        try:
            if now-datetime.fromisoformat(previous['checkedAt'])<timedelta(hours=3):
                return previous
        except (KeyError,TypeError,ValueError):
            pass
    attempted={}
    audit={'expectedAsOf':expected,'checkedAt':now.isoformat(),'runId':os.getenv('GITHUB_RUN_ID',''),
           'lastSuccessAt':previous.get('lastSuccessAt'),'source':'Traders-web (licensed only)',
           'status':'license_required','reason':'TRADERS_REPUBLICATION_AUTHORIZED is not confirmed'}
    if permission:
        try:
            friday_update(now,attempted)
            audit.update(status='retrieved' if attempted.get('count',0)>=300 and all(x.get('status')=='retrieved' for x in attempted.get('pages',[])) else 'partial',
                         reason='Retrieved market lists; overall top 300 not certified',lastSuccessAt=now.isoformat())
        except Exception as exc:
            audit.update(status='failed',reason=str(exc)[:450])
    # Read again after successful Friday write; a failure changes only metadata.
    if DATA.exists():
        result=json.loads(DATA.read_text())
        audit.update(savedAsOf=result.get('asOf'),savedCount=len(result.get('candidates',[])),
                     attemptedPages=attempted.get('pages',[]))
        result['rankingRefreshAudit']=audit
        atomic_json_write(DATA,result)
    print('[RANKING AUDIT] '+json.dumps(audit,ensure_ascii=False))
    return audit


def technical_batch(stocks, asof, limit=40):
    """Rotate oldest/unattempted rows first instead of starving rows after 40."""
    missing=[s for s in stocks if not (s.get('volumeDayAsOf')==asof and all(s.get(k) is not None for k in
            ('ma5','ma25','ma75','ma100','ma200','ma250','ma300','rsi','volumeRatio')))]
    return sorted(missing,key=lambda s:s.get('technicalCheckedAt') or '')[:limit]


def daily_update():
    ranking_audit=ranking_refresh_if_needed()
    if not DATA.exists():return
    data=json.loads(DATA.read_text())
    if data.get('sourceStatus')=='historical-reference':
        print('[INFO] Seed reference data is preserved, until first Friday live update')
        return
    started=datetime.now(JST)
    before=json.dumps(data,sort_keys=True)
    asof=data['asOf']
    candidates=refresh_targets(data['candidates'],limit=None)
    # The ranking can predate the upgraded schema. Retry missing Friday evidence,
    # but never substitute the current trading day's volume or price.
    for stock in technical_batch(candidates,asof):
        stock['technicalCheckedAt']=datetime.now(JST).isoformat()
        try:
            result=maybe_price_history(stock['code'],asof)
            bars=result.get('ohlcvEvidence') or []
            if not bars or bars[-1]['date']!=asof or abs(float(bars[-1]['close'])-float(stock['close']))>0.01:
                raise ValueError('Ranking close and exact-date history do not match')
            stock.update(result,technicalFetchStatus='retrieved',technicalLastSuccessAt=stock['technicalCheckedAt'])
        except Exception as exc:
            stock.update(technicalFetchStatus='failed',technicalFetchError=str(exc)[:180])
        stock['dailyLiquidityVerified']=bool(stock.get('volumeDayAsOf')==asof and
            stock.get('volumeDay',0)>=10000 and stock.get('turnoverThousand',0)>=50000 and stock.get('close',0)>=250)

    run_refresh_stage(data,'earningsListing',lambda:enrich_earnings(data['candidates']))
    earnings_targets=sorted(candidates,key=lambda x:x.get('earningsSecondaryCheckedAt') or '')[:40]
    run_refresh_stage(data,'earningsSecondary',lambda:enrich_earnings_secondary(earnings_targets,asof),earnings_targets,'earningsSecondaryStatus')
    sector_targets=sorted((x for x in candidates if x.get('sectorMetadataStatus')!='retrieved'),key=lambda x:x.get('sectorMetadataCheckedAt') or '')[:40]
    run_refresh_stage(data,'sectorMetadata',lambda:enrich_sector_metadata(sector_targets,asof),sector_targets,'sectorMetadataStatus')
    run_refresh_stage(data,'credit',lambda:refresh_margin(candidates),candidates,'creditFetchStatus')
    run_refresh_stage(data,'short',lambda:refresh_shorts(candidates),candidates,'shortFetchStatus')
    # Existing UI consumes dated session closes, never a noon bar as final.
    run_refresh_stage(data,'quotes',lambda:refresh_week_quotes(data),candidates,'latestQuoteStatus')
    data['dailyRefreshCheckedAt']=datetime.now(JST).isoformat()
    run_refresh_stage(data,'candleCoverage',lambda:refresh_live_candle_coverage(data))
    # Store diagnostics with the evidence in the same atomic data file.
    from weekly_review import selection_diagnostics
    try:
        data['selectionDiagnostics']=selection_diagnostics(data)
    except Exception as exc:
        data['selectionDiagnostics']={'asOf':asof,'status':'failed','error':type(exc).__name__}
    from treasury_yields import refresh_treasury
    refresh_treasury(data)
    finished=datetime.now(JST)
    run_id=os.getenv('GITHUB_RUN_ID','')
    schedule=os.getenv('SWING_REFRESH_SCHEDULE','')
    data['dailyRefreshCheckedAt']=finished.isoformat()
    data['dailyRefreshAudit']={'startedAt':started.isoformat(),'finishedAt':finished.isoformat(),
        'elapsedSeconds':round((finished-started).total_seconds(),2),
        'trigger':os.getenv('GITHUB_EVENT_NAME','local'),
        'schedule':schedule if schedule in ('0 3 * * *','0 9 * * *','10 8 * * 1-5','15 10 * * 1-5','15 12 * * 1-5') else '',
        'runId':run_id if run_id.isdigit() else None,
        'status':'completed_with_unverified_items' if any(v.get('status')!='retrieved' for v in data.get('refreshStages',{}).values()) or data.get('selectionDiagnostics',{}).get('status')=='failed' else 'completed'}
    if ranking_audit.get('status')!='retrieved' or data.get('treasuryYields',{}).get('status')!='retrieved':
        data['dailyRefreshAudit']['status']='completed_with_unverified_items'
    # Track exact scheduled slots separately from manual or delayed other jobs.
    if data['dailyRefreshAudit']['trigger']=='schedule' and schedule in ('0 3 * * *','0 9 * * *'):
        slot='12:00' if schedule=='0 3 * * *' else '18:00'
        data.setdefault('scheduledRefreshHistory',{})[slot]=dict(data['dailyRefreshAudit'])
    from operations_health import record_refresh, retryable_stages
    data['dailyRefreshAudit']['retryableStages']=retryable_stages(data)
    record_refresh(data,data['dailyRefreshAudit'],os.getenv('SWING_RECOVERY_FOR'))
    print('[REFRESH AUDIT] '+json.dumps(data['dailyRefreshAudit'],ensure_ascii=False))
    if json.dumps(data,sort_keys=True)!=before:
        data['lastCheckedAt']=datetime.now(JST).strftime('%Y-%m-%d %H:%M JST')
        atomic_json_write(DATA,data)
        print('[OK] Filled historical Monday/Friday price outcomes')
    else:print('[INFO] No new comparable historical prices available')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--mode',choices=['friday','daily'],required=True)
    args=p.parse_args()
    try:
        if args.mode=='friday':
            result=ranking_refresh_if_needed(force=True)
            if result['status'] in ('failed','license_required'):
                sys.exit(1)
        else:
            daily_update()
    except Exception as exc:
        print(f'[ERROR] Update incomplete: {exc}',file=sys.stderr)
        sys.exit(1)
