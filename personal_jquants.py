"""Personal J-Quants V2 CSV exporter. Never run in GitHub Actions or publish outputs."""
import argparse
import csv
import getpass
import math
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

BASE = 'https://api.jquants.com/v2'
JST = ZoneInfo('Asia/Tokyo')
DOC = 'https://jpx-jquants.com/ja/spec/'
MARKETS = {'0111','0112','0113'}


def number(value):
    if isinstance(value,bool) or value is None:
        return None
    try:
        n=float(value)
        return n if math.isfinite(n) else None
    except (ValueError,TypeError):
        return None


def whole(value):
    n=number(value)
    return int(n) if n is not None and n>=0 and n.is_integer() else None


def fetch_rows(session, key, path, params):
    rows=[]; seen=set(); query=dict(params)
    for _ in range(100):
        r=session.get(BASE+path,params=query,headers={'x-api-key':key},
                      timeout=(10,60),allow_redirects=False)
        if r.status_code!=200:
            raise RuntimeError(f'J-Quants HTTP {r.status_code}; check API plan/key or retry later')
        doc=r.json()
        data=doc.get('data')
        if not isinstance(data,list) or any(not isinstance(x,dict) for x in data):
            raise ValueError('Unexpected API response')
        rows.extend(data)
        cursor=doc.get('pagination_key')
        if not cursor:
            return rows
        if not isinstance(cursor,str) or cursor in seen:
            raise ValueError('Repeated or invalid pagination key')
        seen.add(cursor); query['pagination_key']=cursor
    raise ValueError('Pagination safety limit; no partial export')


def by_code(rows, asof):
    out={}
    for r in rows:
        if r.get('Date')!=asof:
            raise ValueError('API returned a different reference date')
        code=r.get('Code')
        if not isinstance(code,str) or not re.fullmatch(r'[0-9]{3}[0-9A-Z]0',code):
            continue
        if code in out and out[code]!=r:
            raise ValueError('Conflicting duplicate code')
        out[code]=r
    return out


def ranking_rows(master, current, previous, asof, prior):
    universe=by_code(master,asof); latest=by_code(current,asof); earlier=by_code(previous,prior)
    if not universe or not latest or not earlier:
        raise ValueError('Missing master or date-specific stock data')
    out=[]; missing=0; eligible=0
    for code,m in universe.items():
        if m.get('Mkt') not in MARKETS or m.get('ProdCat')!='011':
            continue
        eligible+=1
        a,b=latest.get(code,{}),earlier.get(code,{})
        close,adj,oldadj=(number(x) for x in (a.get('C'),a.get('AdjC'),b.get('AdjC')))
        vol,turn=whole(a.get('Vo')),whole(a.get('Va'))
        name=m.get('CoName')
        if any(v is None or v<=0 for v in (close,adj,oldadj)) or vol is None or turn is None or not name:
            missing+=1; continue
        # Both adjusted closes come from current API retrieval. Equivalent previous
        # close on current raw price scale; not an actual historic trade price.
        equivalent=close*oldadj/adj
        if not math.isfinite(equivalent) or equivalent<=0:
            missing+=1; continue
        gain=close/equivalent-1
        out.append((gain,dict(code=code[:4],name=name,asOf=asof,close=close,
            previousClose=f'{equivalent:.10f}',volumeDay=vol,turnoverYen=turn,
            source=DOC+'eq-bars-daily')))
    out.sort(key=lambda x:(-x[0],x[1]['code']))
    return [row for _,row in out[:300]],eligible,missing


def margin_rows(rows, asof, today):
    result=[]
    for code,r in by_code(rows,asof).items():
        pub=r.get('PubDate')
        try:
            if not asof<=date.fromisoformat(pub).isoformat()<=today:
                continue
        except (ValueError,TypeError):
            continue
        buy,sell=whole(r.get('LongVol')),whole(r.get('ShrtVol'))
        if buy is None or sell is None:
            continue
        result.append(dict(code=code[:4],asOf=asof,publishedOn=pub,buy=buy,sell=sell,
                           source=DOC+'mkt-margin-int'))
    return result


def scheduled_earnings_rows(rows, start, end, checked):
    """Positive reports only. Missing records never mean clearance for a stock."""
    earliest={}
    for r in rows:
        code=r.get('Code','')
        pub=r.get('PubDate','')
        planned=r.get('SchDate','')
        if not isinstance(code,str) or not re.fullmatch(r'[0-9]{3}[0-9A-Z]0',code):
            continue
        if not planned:
            continue
        try:
            if date.fromisoformat(pub).isoformat()!=pub or date.fromisoformat(planned).isoformat()!=planned:
                raise ValueError('Invalid date')
        except (ValueError,TypeError):
            raise ValueError('Invalid earnings response date')
        if pub>checked or not start<=planned<=end:
            raise ValueError('Unexpected future publication or scheduled date outside query')
        old=earliest.get(code)
        if old is None or (planned,pub)<(old['earningsDate'],old['publishedOn']):
            earliest[code]=dict(code=code[:4],asOf=checked,tradeMonday=start,tradeFriday=end,
                earningsDate=planned,checkedStatus='scheduled',source=DOC+'fin-earnings-date',
                publishedOn=pub)
    return [earliest[k] for k in sorted(earliest)]


def output_path(filename):
    # Dedicated user-local folder, outside the repository and common sync roots.
    root=(Path.home()/'.weekly-swing-lab-private').resolve()
    repo=Path(__file__).resolve().parent
    if root==repo or repo in root.parents or any((x/'.git').exists() for x in (root,*root.parents)):
        raise ValueError('Private output folder is inside a Git repository')
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    return root/filename


def write_csv(target, rows):
    if not rows:
        raise ValueError('No validated rows; retained previous CSV')
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8-sig',newline='',dir=target.parent,delete=False) as f:
            tmp=Path(f.name)
            w=csv.DictWriter(f,fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,target)
    finally:
        if tmp and tmp.exists():tmp.unlink()


def main():
    if os.getenv('GITHUB_ACTIONS') or os.getenv('CI'):
        raise RuntimeError('Personal export cannot run in CI')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('kind',choices=['ranking','credit','earnings'])
    p.add_argument('--date',required=True,type=date.fromisoformat)
    p.add_argument('--previous',type=date.fromisoformat)
    p.add_argument('--end',type=date.fromisoformat,help='Holding period end for earnings')
    args=p.parse_args()
    today=datetime.now(JST).date()
    d=args.date
    if args.kind=='earnings':
        if args.previous or args.end is None or not today<=d<=args.end<=d+timedelta(days=6) or d>today+timedelta(days=30):
            raise ValueError('Use a current/future holding period of up to 7 days and --end; no historical clearance')
    elif d>=today:
        raise ValueError('Use a completed previous date only')
    if args.kind=='ranking' and (d.weekday()!=4 or args.previous not in (None,d-timedelta(days=7))):
        raise ValueError('Regular Friday-to-Friday only; holiday weeks are not supported')
    previous=args.previous or d-timedelta(days=7)
    if previous>=d:
        raise ValueError('Previous date must precede current date')
    key=os.getenv('JQUANTS_API_KEY') or getpass.getpass('J-Quants API key: ')
    if not key.strip():raise ValueError('API key required')
    asof,prior=d.isoformat(),previous.isoformat()
    with requests.Session() as session:
        if args.kind=='ranking':
            m=fetch_rows(session,key,'/equities/master',{'date':asof})
            a=fetch_rows(session,key,'/equities/bars/daily',{'date':asof})
            b=fetch_rows(session,key,'/equities/bars/daily',{'date':prior})
            rows,total,missing=ranking_rows(m,a,b,asof,prior)
            print(f'Eligible master records: {total}; missing/invalid comparison: {missing}; exported: {len(rows)}')
        elif args.kind=='earnings':
            raw=[]
            for i in range((args.end-d).days+1):
                stamp=(d+timedelta(days=i)).isoformat()
                page=fetch_rows(session,key,'/fins/earnings-date',{'scheduled_date':stamp})
                if any(x.get('SchDate')!=stamp for x in page):
                    raise ValueError('Unexpected scheduled date from API')
                raw.extend(page)
            rows=scheduled_earnings_rows(raw,asof,args.end.isoformat(),today.isoformat())
            print('Positive scheduled reports only. No record is NOT clearance; verify official IR separately.')
        else:
            rows=[]
            for stamp in (asof,prior):
                r=fetch_rows(session,key,'/markets/margin-interest',{'date':stamp})
                valid=margin_rows(r,stamp,today.isoformat())
                if not valid:raise ValueError('No validated margin rows for requested date')
                rows.extend(valid)
        target=output_path(f'{args.kind}-{asof}.csv')
        write_csv(target,rows)
        print(f'Private local CSV: {target} ({len(rows)} rows). Do not publish or sync to GitHub.')


if __name__=='__main__':
    try:main()
    except Exception as exc:
        # Do not print raw HTTP requests, headers or API keys.
        print(f'Export failed ({type(exc).__name__}): {exc if isinstance(exc,(ValueError,RuntimeError)) else "check network or file permissions"}',file=sys.stderr)
        sys.exit(1)
