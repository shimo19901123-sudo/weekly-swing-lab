"""Collect published short disclosures only. Absence is not a zero position."""
import os
import re
from datetime import date, datetime
from io import BytesIO
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from jpx_margin import get

SOURCE = 'https://www.jpx.co.jp/markets/public/short-selling/'
JST = ZoneInfo('Asia/Tokyo')


def day(value):
    try:
        return date.fromisoformat(str(value).strip().replace('/','-')[:10]).isoformat()
    except ValueError:
        try:
            return datetime.strptime(str(value).strip(),'%Y/%m/%d').date().isoformat()
        except ValueError:
            return None


def discover(html):
    links=[]
    for tr in BeautifulSoup(html,'html.parser').select('tr'):
        m=re.search(r'20\d{2}/\d{1,2}/\d{1,2}',tr.get_text(' ',strip=True))
        if not m:
            continue
        published=day(m.group())
        for a in tr.select('a[href]'):
            u=urljoin(SOURCE,a['href'])
            if urlparse(u).hostname=='www.jpx.co.jp' and re.search(r'\.xlsx?$',urlparse(u).path,re.I):
                links.append((published,u))
    return sorted(set(links),reverse=True)


def ratio(value):
    # JPX specifies fractional Excel values displayed as percentages.
    import math
    try:
        s=str(value).strip()
        v=float(s[:-1]) if s.endswith('%') else float(s)*100
        return round(v,4) if math.isfinite(v) and 0<=v<=100 else None
    except (ValueError,TypeError):
        return None


def parse_sheet(df, published, source, wanted):
    import pandas as pd
    aliases={
      'code':('銘柄コード','Code of Stock'),
      'name':('商号・名称・氏名','商号、名称又は氏名','Name of Short Seller'),
      'day':('計算年月日','Date of Calculation'),
      'ratio':('空売り残高割合','Ratio of Short Position to Shares Outstanding'),
      'shares':('空売り残高数量','Number of Short Position in Share'),
      'previousDay':('直近計算年月日','Date of Calculation in Previous Reporting'),
      'previousRatio':('直近空売り残高割合','Ratio of Short Position in Previous Reporting')}
    def norm(x):
        return re.sub(r'[\s、・,]','',str(x)).lower()
    for i in range(min(20,len(df))):
        header=[norm(v) for v in df.iloc[i]]
        cols={}
        for k, options in aliases.items():
            for j,h in enumerate(header):
                if k in ('day','ratio') and ('直近' in h or 'previous' in h):
                    continue
                if any(norm(a) in h for a in options):
                    cols[k]=j
                    break
        if not all(k in cols for k in ('code','name','day','ratio','shares')):
            continue
        rows=[]
        for _,r in df.iloc[i+1:].iterrows():
            def v(k):
                return r.iloc[cols[k]] if k in cols else None
            code=str(v('code')).strip().removesuffix('.0')
            if len(code)==5 and code.endswith('0'):
                code=code[:4]
            if code not in wanted:
                continue
            name=str(v('name')).strip()
            asof=day(v('day'))
            pct=ratio(v('ratio'))
            if not name or name in ('個人','nan','None') or not asof or asof>published or pct is None:
                continue
            try:
                shares=float(str(v('shares')).replace(',',''))
                if not shares.is_integer() or shares<0:
                    continue
            except (ValueError,TypeError):
                continue
            previous=day(v('previousDay'))
            prev=ratio(v('previousRatio')) if previous and previous<asof else None
            rows.append(dict(reporter=name,code=code,asOf=asof,publishedOn=published,
                ratioPct=pct,shares=int(shares),previousAsOf=previous if prev is not None else None,
                previousRatioPct=prev,deltaPp=round(pct-prev,4) if prev is not None else None,source=source))
        return rows
    raise ValueError('JPX short disclosure header not recognized')


def refresh_shorts(stocks, now=None):
    import pandas as pd
    now=now or datetime.now(JST)
    checked=now.isoformat()
    for s in stocks:
        s.update(shortCheckedAt=checked,shortFetchStatus='missing')
    if not stocks:
        return
    if os.environ.get('JPX_REPUBLICATION_AUTHORIZED') != 'true':
        for s in stocks:
            s.update(shortFetchStatus='license_required',shortFetchError='JPX republication permission not confirmed; see https://www.jpx.co.jp/term-of-use/')
        return
    try:
        links=discover(get(SOURCE))[:5]
        if not links:
            raise ValueError('No JPX short disclosure links')
        rows=[]
        failures=[]
        successful=[]
        for published,url in links:
            try:
                if not published or published>now.date().isoformat():
                    continue
                df=pd.read_excel(BytesIO(get(url)),header=None)
                rows.extend(parse_sheet(df,published,url,{str(s['code']) for s in stocks}))
                successful.append(published)
            except Exception as exc:
                failures.append(str(exc)[:100])
        if not successful:
            raise ValueError('No validated disclosure files: '+'; '.join(failures))
        for s in stocks:
            old=s.get('shortDisclosures') or []
            found=[r for r in rows if r['code']==str(s['code'])]
            merged={(r['reporter'],r['asOf']):r for r in old}
            for r in sorted(found,key=lambda x:x['publishedOn']):
                key=(r['reporter'],r['asOf'])
                if key not in merged or r['publishedOn']>=merged[key]['publishedOn']:
                    merged[key]=r
            s['shortDisclosures']=sorted(merged.values(),key=lambda r:(r['asOf'],r['publishedOn']),reverse=True)[:80]
            s.update(shortFetchStatus='partial' if failures else 'retrieved' if found else 'no_new_disclosure',
                     shortLastSuccessAt=checked,shortPublicationCheckedThrough=max(successful),
                     shortFetchError='; '.join(failures)[:180] if failures else None)
    except Exception as exc:
        for s in stocks:
            s.update(shortFetchStatus='failed',shortFetchError=str(exc)[:180])
