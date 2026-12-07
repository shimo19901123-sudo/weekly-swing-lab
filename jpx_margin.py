"""JPX daily margin balances: shares, not yen. Never infer missing rows as zero."""
import os
import re
from datetime import date, datetime
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SOURCE = 'https://www.jpx.co.jp/markets/statistics-equities/margin/01.html'
JST = ZoneInfo('Asia/Tokyo')
N = r'[0-9][0-9,]*'
D = r'(?:[▲△−-]\s*)?' + N
R = r'(?:[0-9]+(?:\.[0-9]+)?\s*%|\*|-)'
ROW = re.compile(r'(?<!\w)([0-9]{3}[0-9A-Z])0\s+JP[A-Z0-9]{10}\s+株\s*数\s*Shs\.\s+'
                 + r'\s+'.join('('+x+')' for x in (N,D,R,N,D,R,N,D,N,D,N,D,N,D)) + r'\s*$')


def integer(v):
    return int(v.replace(',', '').replace(' ', '').replace('▲','-').replace('△','-').replace('−','-'))


def parse_line(line):
    m = ROW.search(line.strip())
    if not m:
        return None
    code, sell, ds, _, buy, db, _, s1, ds1, s2, ds2, b1, db1, b2, db2 = m.groups()
    sell, ds, buy, db, s1, ds1, s2, ds2, b1, db1, b2, db2 = map(integer,
        (sell, ds, buy, db, s1, ds1, s2, ds2, b1, db1, b2, db2))
    # Cross-check totals against independent general/standard margin columns.
    if (sell != s1+s2 or buy != b1+b2 or ds != ds1+ds2 or db != db1+db2
            or sell-ds < 0 or buy-db < 0):
        return None
    ps, pb = sell-ds, buy-db
    return code, dict(creditBuy=buy, creditSell=sell, creditDelta=db,
        creditSellDelta=ds, creditPreviousBuy=pb, creditPreviousSell=ps,
        creditRatio=round(buy/sell,4) if sell else None,
        creditPreviousRatio=round(pb/ps,4) if ps else None,
        creditBuyChangePct=round(db/pb*100,4) if pb else None,
        creditSellChangePct=round(ds/ps*100,4) if ps else None)


def get(url):
    response = requests.get(url, timeout=(10,60), headers={'User-Agent':'WeeklySwingLab research'})
    response.raise_for_status()
    if urlparse(response.url).hostname != 'www.jpx.co.jp':
        raise ValueError('Unexpected redirect')
    return response.content


def discover(html):
    links = []
    for a in BeautifulSoup(html,'html.parser').select('a[href]'):
        u = urljoin(SOURCE,a['href'])
        m = re.search(r'/(20\d{6})_mtall\.pdf$',u)
        if m and urlparse(u).hostname=='www.jpx.co.jp':
            raw=m.group(1)
            links.append((date.fromisoformat(raw[:4]+'-'+raw[4:6]+'-'+raw[6:]).isoformat(),u))
    return sorted(set(links),reverse=True)


def parse_pdf(content, expected, wanted):
    import fitz
    with fitz.open(stream=content,filetype='pdf') as doc:
        first=doc[0].get_text(sort=True)
        dates=re.findall(r'20\d{2}/\d{1,2}/\d{1,2}',first)
        normalized=[date(*map(int,d.split('/'))).isoformat() for d in dates]
        if expected not in normalized or 'Shs.' not in first:
            raise ValueError('Disclosure header/date not verified')
        published=sorted(set(d for d in normalized if d>expected))
        if len(published)!=1:
            raise ValueError('Publication date not verified')
        rows={}
        duplicates=set()
        for page in doc:
            for line in page.get_text(sort=True).splitlines():
                result=parse_line(line)
                if result and result[0] in wanted:
                    code, values=result
                    if code in rows and rows[code]!=values:
                        duplicates.add(code)
                    rows[code]=values
        for code in duplicates:
            rows.pop(code,None)
        return published[0],rows


def refresh_margin(stocks, now=None):
    now=now or datetime.now(JST)
    checked=now.isoformat()
    for s in stocks:
        s.update(creditCheckedAt=checked,creditFetchStatus='missing')
    if not stocks:
        return
    if os.environ.get('JPX_REPUBLICATION_AUTHORIZED') != 'true':
        for s in stocks:
            s.update(creditFetchStatus='license_required',creditFetchError='JPX republication permission not confirmed; see https://www.jpx.co.jp/term-of-use/')
        return
    try:
        links=discover(get(SOURCE))
        if not links:
            raise ValueError('No daily JPX PDF links')
        asof,url=links[0]
        published,rows=parse_pdf(get(url),asof,{str(s['code']) for s in stocks})
        if published>now.date().isoformat():
            raise ValueError('Future publication')
        previous=next((d for d,_ in links if d<asof),None)
        for s in stocks:
            values=rows.get(str(s['code']))
            if values is None:
                s['creditFetchError']='No validated share row'
                continue
            if asof < (s.get('creditAsOf') or ''):
                s['creditFetchError']='Older than retained data'
                continue
            s.update(values,creditAsOf=asof,creditPreviousAsOf=previous,
                     creditPublishedOn=published,creditSource=url,
                     creditLastSuccessAt=checked,creditFetchStatus='retrieved',
                     creditFetchError=None,creditDeltaBasis='previous-session-shares')
    except Exception as exc:
        for s in stocks:
            s.update(creditFetchStatus='failed',creditFetchError=str(exc)[:180])
