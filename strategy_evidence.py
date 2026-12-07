"""Dated, auditable selection observations. This module never adjusts a score."""
from datetime import date
from math import isfinite

JPX_SHORT = 'https://www.jpx.co.jp/markets/public/short-selling/index.html'
JPX_SECTOR = 'https://www.jpx.co.jp/markets/indices/realvalues/01.html'
VERSION = 1


def number(v):
    try:
        f = float(v)
        return f if not isinstance(v, bool) and isfinite(f) else None
    except (ValueError, TypeError):
        return None


def day(v):
    try:
        return date.fromisoformat(v).isoformat() == v
    except (ValueError, TypeError):
        return False


def row(key, label, status, detail, source=None):
    out = dict(key=key, label=label, status=status, detail=detail)
    if source:
        out['source'] = source
    return out


def analyze_ohlcv(bars, asof, candles):
    """Use completed, unique sessions only; refuse a stale last observation."""
    by_date = {}
    for b in bars:
        d = b.get('date')
        x = [number(b.get(k)) for k in ('open', 'high', 'low', 'close', 'volume')]
        if not day(d) or d > asof or None in x:
            continue
        o, hi, lo, c, v = x
        if 0 < lo <= min(o, c) <= max(o, c) <= hi and v >= 0:
            by_date[d] = (o, hi, lo, c, v)
    ds = sorted(by_date)
    if len(ds) < 25 or ds[-1] != asof:
        return {}
    vals = [by_date[d] for d in ds]
    cl = [x[3] for x in vals]
    hi = [x[1] for x in vals]
    lo = [x[2] for x in vals]
    vols = [x[4] for x in vals]
    start = max(2, len(ds) - 45)
    end = len(ds) - 2
    pivots_h = [i for i in range(start, end) if all(hi[i] > hi[j] for j in (i-2,i-1,i+1,i+2))]
    pivots_l = [i for i in range(start, end) if all(lo[i] < lo[j] for j in (i-2,i-1,i+1,i+2))]
    structure, swing = None, {}
    if len(pivots_h) >= 2 and len(pivots_l) >= 2:
        h1,h2 = pivots_h[-2:]
        l1,l2 = pivots_l[-2:]
        swing = dict(highs=[[ds[i],round(hi[i],2)] for i in (h1,h2)], lows=[[ds[i],round(lo[i],2)] for i in (l1,l2)])
        alternating = h1 < l1 < h2 < l2 or l1 < h1 < l2 < h2
        if alternating:
            structure = ('higher' if hi[h2] > hi[h1] and lo[l2] > lo[l1] else
                         'lower' if hi[h2] < hi[h1] and lo[l2] < lo[l1] else 'mixed')
    pullback = None
    for h in reversed(pivots_h):
        before = [i for i in pivots_l if i < h]
        after = [i for i in pivots_l if h < i]
        if not before or not after:
            continue
        a, b = before[-1], after[-1]
        if len(ds)-1-b > 12 or h-a > 20 or b-h > 15:
            break
        last = len(ds)-1
        vb = sum(vols[h+1:b+1])/(b-h)
        va = sum(vols[a+1:h+1])/(h-a)
        pullback = dict(priorLow=round(lo[a],2), high=round(hi[h],2), low=round(lo[b],2),
                        lowDate=ds[b], highDate=ds[h], holds=lo[b]>lo[a] and min(lo[b+1:])>=lo[b],
                        breaks=cl[last]>hi[h], volumeRatio=round(vb/va,2) if va>0 else None)
        break
    def slope(n):
        if len(cl) < n+5:
            return None
        old = sum(cl[-n-5:-5])/n
        return round((sum(cl[-n:])/n/old-1)*100,2) if old>0 else None
    up = [vols[i] for i in range(len(cl)-20,len(cl)) if cl[i]>cl[i-1]]
    down = [vols[i] for i in range(len(cl)-20,len(cl)) if cl[i]<cl[i-1]]
    return dict(asOf=asof, availableBars=len(ds), firstDate=ds[0], structure=structure, pivots=swing,
                pullback=pullback, ma200Slope5=slope(200), ma300Slope5=slope(300),
                fridayChange=round((cl[-1]/cl[-2]-1)*100,2),
                precedingFourChange=round((cl[-2]/cl[-6]-1)*100,2),
                fridayVolumeRatio=round(vols[-1]/(sum(vols[-21:-1])/20),2) if sum(vols[-21:-1])>0 else None,
                upDownVolumeRatio=round((sum(up)/len(up))/(sum(down)/len(down)),2) if up and down and sum(down)>0 else None,
                patterns=[str(x.get('name')) for x in (candles or {}).get('patterns',[]) if x.get('name')],
                candleObserved=(candles or {}).get('status')=='observed')


def evidence(stock, asof, learning=None):
    t = stock.get('technicalEvidence') or {}
    if t.get('asOf') != asof:
        t = {}
    c = stock.get('candleAnalysis') or {}
    if c.get('asOf') == asof and c.get('status') == 'observed':
        names = [x['name'] for x in c.get('patterns',[]) if x.get('name')]
        sakata = row('sakata','酒田57分類','partial' if c.get('availableBars',0)<60 else 'observed' if names else 'no_match',
                     f'{asof} 完成日足：'+('、'.join(names) if names else ('履歴不足。一部の判定のみで一致なし' if c.get('availableBars',0)<60 else '機械判定で一致なし（優位性の証明ではない）')))
    else:
        sakata = row('sakata','酒田57分類','unavailable','基準日までの連続日足が未取得。')
    d = t.get('structure')
    pivots = t.get('pivots') or {}
    pairs = '／'.join(label+' '+ ' → '.join(f'{x[1]:g}円（{x[0]}）' for x in pivots.get(k,[])) for k,label in (('highs','高値'),('lows','安値'))) if pivots else ''
    dow = row('dow','ダウ理論','observed' if d else 'unavailable',
              ({'higher':'高値・安値とも切り上げ。','lower':'高値・安値とも切り下げ。','mixed':'高値と安値の方向が揃わない。'}[d]+' '+pairs) if d else '交互に確定した山・谷が不足。')
    p=t.get('pullback')
    if p:
        ratio=p.get('volumeRatio')
        result=('押し安値維持・終値が戻り高値を上抜け' if p['holds'] and p['breaks'] else
                '押し安値維持・戻り高値は未突破' if p['holds'] else '押し安値維持の条件外')
        pull=row('pullback','N字・押し目','observed',f"{result}。戻り高値 {p['high']:g}円／押し安値 {p['low']:g}円。"
                 +(f'調整時／上昇時の平均出来高 {ratio:.2f}倍。' if ratio is not None else '期間の出来高比較は未取得。'))
    else:
        pull=row('pullback','N字・押し目','unavailable','基準日前の山谷から押し目を比較できない。')
    shorts=stock.get('shortEvidence') or {}
    sdate=shorts.get('asOf')
    actual=number(shorts.get('deltaPp'))
    src=shorts.get('source')
    if not (day(sdate) and sdate<=asof and actual is not None and isinstance(src,str) and src.startswith('https://www.jpx.co.jp/')):
        actual=None
    short=row('short','機関空売り','observed' if actual is not None else 'unavailable',
              f'{sdate} 同一報告者の公表残高割合の比較 {actual:+.2f}ポイント。報告外の残高・建値・目的は不明。' if actual is not None else
              '比較可能な公表残高の推移を未取得。非公表を残高ゼロとみなさない。',src if actual is not None else JPX_SHORT)
    sx=stock.get('sectorEvidence') or {}
    sd=sx.get('asOf')
    a,b=(number(sx.get(k)) for k in ('fiveDay','topixFiveDay'))
    tr=number(sx.get('turnoverRatio')); breadth=number(sx.get('breadth'))
    src=sx.get('source')
    if sd==asof and a is not None and b is not None and isinstance(src,str) and src.startswith('https://www.jpx.co.jp/'):
        label=str(stock.get('sector') or '業種')
        extra=f'／売買代金20日平均比 {tr:.2f}倍' if tr is not None and tr>=0 else '／売買代金比較なし'
        extra+=f'／騰落銘柄比率 {breadth:.1f}%' if breadth is not None and 0<=breadth<=100 else '／騰落銘柄比率なし'
        sector=row('sector','セクター資金集中','observed' if tr is not None and tr>=0 and breadth is not None and 0<=breadth<=100 else 'partial',
                   f'{sd} {label}：TOPIX比 {a-b:+.2f}ポイント{extra}。純資金流入ではない。',src)
    else:
        sector=row('sector','セクター資金集中','unavailable','同一基準日の業種・TOPIX週次値と売買代金・騰落銘柄比率を未取得。',JPX_SECTOR)
    ud=t.get('upDownVolumeRatio')
    keith=row('keith','Keith（上昇の持続性）','partial' if ud is not None or actual is not None else 'unavailable',
              (f'上昇日／下落日の平均出来高 {ud:.2f}倍。' if ud is not None else '上昇日／下落日の出来高比較なし。')
              +('公表空売りの変化を確認。' if actual is not None else '公表空売りの変化は未取得。')+' 買い戻し主導・新規買いは断定不可。')
    long=[f'{n}MAの5営業日前比 {t[k]:+.2f}%' for n,k in ((200,'ma200Slope5'),(300,'ma300Slope5')) if t.get(k) is not None]
    close,ma25=(number(stock.get(k)) for k in ('close','ma25'))
    if close and ma25 and ma25>0 and stock.get('priceAsOf')==asof:
        long.append(f'25MA乖離 {(close/ma25-1)*100:+.2f}%')
    haru=row('haru','はるくん（長期線・過熱）','partial' if long or p else 'unavailable',
             ('／'.join(long)+'。' if long else '長期線の傾き・乖離率は未取得。')+(f" 押し安値{'維持' if p['holds'] else 'の維持条件外'}。" if p else ' 押し目は未判定。')+' 業種比較は別欄。')
    f,w=t.get('fridayChange'),t.get('precedingFourChange')
    future=row('future','未来手法（金曜の先行・初動）','partial' if f is not None else 'unavailable',
               (f'金曜 {f:+.2f}%／その前4営業日 {w:+.2f}%。' if f is not None and w is not None else '日別の上昇比較は未取得。')
               +(' 直近の戻り高値の終値上抜けを観測。' if p and p['breaks'] else '')+' 過去ランキングの初回／2回目は未確認。')
    learn=learning or {}
    ls=learn.get('status')
    active=ls=='active'
    historical=ls is not None
    applied=stock.get('decisionScore',0)-stock.get('baseScore',0) if historical else 0
    learning_row=row('learning','過去の反省・学習','observed' if active else 'not_applied' if historical else 'unavailable',
                      (f'有効週 {learn.get("totalCompleteWeeks","?")}／最低 {learn.get("minimumWeeks",16)}。'
                       + (f'既存ルールによる点数差 {applied:+d}。' if active else '学習補正なし（履歴不足）。')) if historical else '事前スナップショットに学習状況未保存。')
    return dict(version=VERSION,asOf=asof,items=[sakata,dow,pull,keith,haru,future,short,sector,learning_row])
