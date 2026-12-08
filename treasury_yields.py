"""US Treasury official daily par yields; independent research reference only."""
from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET

import requests

URL='https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml'
SOURCE='https://home.treasury.gov/treasury-daily-interest-rate-xml-feed'
D='{http://schemas.microsoft.com/ado/2007/08/dataservices}'
M='{http://schemas.microsoft.com/ado/2007/08/dataservices/metadata}'
JST=ZoneInfo('Asia/Tokyo')
NY=ZoneInfo('America/New_York')


def parse_yields(raw, cutoff):
    if len(raw)>2_000_000 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('Unsafe or oversized XML')
    root=ET.fromstring(raw)
    rows={}
    for node in root.iter(M+'properties'):
        stamp=node.findtext(D+'NEW_DATE') or node.findtext(D+'NEW_DATE'.lower())
        if not stamp:
            continue
        day=date.fromisoformat(stamp[:10])
        if day>cutoff or day.weekday()>=5:
            continue
        values={}
        for key,field in [('2y','BC_2YEAR'),('10y','BC_10YEAR')]:
            raw_value=node.findtext(D+field)
            try:
                v=Decimal(raw_value or '')
            except InvalidOperation:
                continue
            if v.is_finite() and 0<=v<=30:
                values[key]=v
        if len(values)!=2:
            continue
        if day in rows and rows[day]!=values:
            raise ValueError('Conflicting duplicate yield date')
        rows[day]=values
    return rows


def fetch_month(month):
    r=requests.get(URL,params={'data':'daily_treasury_yield_curve',
                    'field_tdr_date_value_month':month},timeout=(5,15),
                    allow_redirects=False)
    if r.status_code!=200:
        raise ValueError('Treasury HTTP '+str(r.status_code))
    return r.content


def refresh_treasury(data, now=None, fetcher=None):
    now=now or datetime.now(JST)
    cutoff=now.astimezone(NY).date()
    previous=data.get('treasuryYields') or {}
    result=dict(previous,checkedAt=now.isoformat(),source=SOURCE)
    try:
        fetcher=fetcher or fetch_month
        months={cutoff.strftime('%Y%m'),(cutoff.replace(day=1)-timedelta(days=1)).strftime('%Y%m')}
        rows={}
        for month in sorted(months):
            for day,v in parse_yields(fetcher(month),cutoff).items():
                if day.strftime('%Y%m')!=month:
                    raise ValueError('Feed month mismatch')
                rows[day]=v
        days=sorted(rows,reverse=True)
        if len(days)<2:
            raise ValueError('Two complete published dates required')
        day,prior=days[:2]
        if day.isoformat()<(previous.get('asOf') or ''):
            raise ValueError('Older than retained data')
        a,b=rows[day],rows[prior]
        result.update(asOf=day.isoformat(),previousAsOf=prior.isoformat(),
            values={k:float(v) for k,v in a.items()},
            previousValues={k:float(v) for k,v in b.items()},
            changeBp={k:float((a[k]-b[k])*100) for k in a},
            spread10y2yBp=float((a['10y']-a['2y'])*100),
            status='retrieved',lastSuccessAt=now.isoformat(),error=None,
            ageCalendarDays=(cutoff-day).days,
            note='米財務省日次パー利回り。米国基準日。リアルタイム値ではない。選定加点なし。')
    except Exception as exc:
        result.update(status='failed',error=type(exc).__name__+': '+str(exc)[:120])
    data['treasuryYields']=result
    return result
