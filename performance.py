"""Observed HTTPS phase durations; never extrapolate to browser experience."""
import json
import math
from statistics import median
from datetime import datetime, timedelta, timezone
from availability import hostname

PHASES = ('dns_ms', 'tcp_ms', 'tls_ms', 'headers_ms')
WINDOWS = (1, 24, 168, 720)


def timing_values(raw):
    if not isinstance(raw, dict):
        return {}
    return {k: raw[k] for k in PHASES if type(raw.get(k)) in (int, float)
            and math.isfinite(raw[k]) and 0 <= raw[k] <= 60000}


def stats(values):
    values = sorted(values)
    return dict(count=len(values), median_ms=round(median(values), 3) if values else None,
                p95_ms=values[math.ceil(.95*len(values))-1] if values else None)


def complete(row):
    return row['status'] == 'OK' and len(row['timings']) == len(PHASES)


def diagnosis(rows):
    # Compare the last three consecutive recorded samples against earlier samples.
    # A failed/incomplete sample interrupts the sequence; not a time-based SLA.
    tail = rows[-3:]
    prior = [r['duration_ms'] for r in rows[:-3] if complete(r)][-30:]
    baseline = median(prior) if len(prior) >= 10 else None
    result = {'state':'INSUFFICIENT', 'baseline_ms':baseline, 'baseline_count':len(prior),
              'recent_count':len(tail), 'threshold_ms':None}
    if baseline is None or len(tail)!=3 or not all(complete(r) for r in tail):
        return result
    threshold = max(baseline*1.5, baseline+200)
    result.update(threshold_ms=threshold, state='DEGRADED' if all(r['duration_ms']>=threshold for r in tail) else 'NO_SUSTAINED_SIGNAL')
    return result


def performance_history(availability, host, hours, now=None):
    host = hostname(host)
    if type(hours) is not int or hours not in WINDOWS:
        raise ValueError('Período inválido. Use 1h, 24h, 7d ou 30d.')
    end = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    start = end-timedelta(hours=hours)
    with availability.connect(availability.db) as c:
        c.execute('BEGIN')
        if not c.execute('SELECT 1 FROM availability_monitors WHERE host=?',(host,)).fetchone():
            raise KeyError('Monitor não encontrado')
        data = c.execute('''SELECT r.id,r.created_at,r.status,r.http,r.duration_ms,r.source,t.evidence
            FROM availability_runs r LEFT JOIN availability_transport t ON t.run_id=r.id
            WHERE r.host=? AND r.created_at>=? AND r.created_at<=? ORDER BY r.created_at,r.id''',
            (host,start.isoformat(timespec='seconds'),end.isoformat(timespec='seconds'))).fetchall()
    rows = []
    for raw in data:
        row = dict(raw)
        evidence = row.pop('evidence')
        try:
            decoded = json.loads(evidence) if evidence else {}
            timings = timing_values(decoded.get('timings')) if isinstance(decoded,dict) else {}
        except (ValueError, TypeError):
            timings = {}
        rows.append({**row,'timings':timings})
    valid = [r for r in rows if complete(r)]
    latest = rows[-1] if rows else None
    dominant = max(PHASES,key=latest['timings'].get) if latest and complete(latest) and sum(latest['timings'].values())>0 else None
    return dict(host=host,hours=hours,start=start.isoformat(),end=end.isoformat(),
                total=len(rows),complete_count=len(valid),missing_count=sum(not r['timings'] for r in rows),
                partial_count=sum(bool(r['timings']) and len(r['timings'])<len(PHASES) for r in rows),
                phases={k:stats([r['timings'][k] for r in valid]) for k in PHASES},
                total_latency=stats([r['duration_ms'] for r in valid]),
                latest=latest,dominant_phase=dominant,diagnosis=diagnosis(rows),recent=list(reversed(rows[-100:])))
