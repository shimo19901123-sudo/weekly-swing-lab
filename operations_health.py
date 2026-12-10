"""Exact-slot evidence and bounded recovery. Does not certify all data sources."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
import argparse
import json
from pathlib import Path

JST=ZoneInfo('Asia/Tokyo')
SLOTS={'0 3 * * *':'12:00','0 9 * * *':'18:00'}
WATCHDOG={'15 4 * * *':'12:00','25 10 * * *':'18:00',
          '43 4 * * *':'12:00','47 10 * * *':'18:00'}


def slot_day(now, slot):
    now=now.astimezone(JST)
    h,m=map(int,slot.split(':'))
    due=now.replace(hour=h,minute=m,second=0,microsecond=0)
    return due


def record_refresh(data, audit, recovery_for=None):
    """Keep 35 days of dated slot evidence, without treating recovery as exact cron."""
    try:
        started=datetime.fromisoformat(audit['startedAt']).astimezone(JST)
        ended=datetime.fromisoformat(audit['finishedAt']).astimezone(JST)
    except (KeyError, ValueError, TypeError):
        return
    if ended<started:
        return
    slot=SLOTS.get(audit.get('schedule')) if audit.get('trigger')=='schedule' else None
    mode='scheduled'
    if slot is None and recovery_for in SLOTS.values():
        slot=recovery_for
        mode='recovery'
    if slot is None:
        return
    due=slot_day(started,slot)
    # A delayed job from yesterday cannot be identified reliably by cron alone.
    # Only accept execution that starts within the bounded same-day window.
    if not due<=started<due+timedelta(hours=3):
        # Keep rejected evidence separate: cron alone cannot identify the intended date.
        rejected=data.setdefault('outOfWindowRefreshLog',{})
        key=str(audit.get('runId') or started.isoformat())+' '+slot+' '+mode
        rejected[key]=dict(audit, slot=slot, mode=mode,
                           reason='outside_same_day_window', intendedDate=None)
        cutoff=(ended.date()-timedelta(days=35)).isoformat()
        data['outOfWindowRefreshLog']={k:v for k,v in rejected.items()
            if str(v.get('finishedAt',''))[:10]>=cutoff}
        return
    key=due.date().isoformat()+' '+slot
    log=data.setdefault('slotExecutionLog',{})
    log.setdefault(key,{})[mode]=dict(audit)
    cutoff=(ended.date()-timedelta(days=35)).isoformat()
    data['slotExecutionLog']={k:v for k,v in log.items() if k[:10]>=cutoff}


def retryable_stages(data):
    """Identify explicit retrieval failures, not missing permissions or unknown data."""
    stages=[]
    for key, result in data.get('refreshStages', {}).items():
        if result.get('status') == 'license_required':
            continue
        if result.get('status') == 'failed' or (result.get('failedCount') or 0) > 0:
            stages.append(key)
    if data.get('treasuryYields', {}).get('status') == 'failed':
        stages.append('treasuryYields')
    return sorted(set(stages))


def recovery_needed(data, cron, now=None):
    now=(now or datetime.now(JST)).astimezone(JST)
    slot=WATCHDOG.get(cron)
    if not slot:
        return None
    due=slot_day(now,slot)
    if not due+timedelta(minutes=60)<=now<due+timedelta(hours=3):
        return None
    entry=data.get('slotExecutionLog',{}).get(due.date().isoformat()+' '+slot,{})
    # A completed run may still contain a transient stage failure.
    # Never repeat a recovery that has already been recorded.
    if entry.get('recovery'):
        return None
    scheduled=entry.get('scheduled')
    if scheduled and not scheduled.get('retryableStages'):
        return None
    return slot


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--watchdog',required=True)
    a=p.parse_args()
    with (Path(__file__).parent/'data.json').open(encoding='utf-8') as f:
        d=json.load(f)
    print(recovery_needed(d,a.watchdog) or '')
