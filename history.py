"""Read-only HTTPS sample analytics. No extrapolation to time-based uptime."""
import math
from datetime import datetime, timedelta, timezone
from availability import hostname

WINDOWS = {1: 12, 24: 48, 168: 28, 720: 30}
FAILURES = {'HTTP_ERROR', 'TLS_ERROR', 'NETWORK_ERROR', 'TIMEOUT'}


def instant(value):
    return value.isoformat(timespec='seconds')


def summarize(rows):
    ok = [r for r in rows if r['status'] == 'OK']
    failed = sum(r['status'] in FAILURES for r in rows)
    durations = sorted(r['duration_ms'] for r in ok)
    known = len(ok) + failed
    return dict(total=len(rows), ok=len(ok), failed=failed,
                unknown=len(rows)-known,
                success_pct=round(100*len(ok)/known, 2) if known else None,
                min_ms=durations[0] if durations else None,
                mean_ms=round(sum(durations)/len(durations), 1) if durations else None,
                max_ms=durations[-1] if durations else None,
                p95_ms=durations[math.ceil(.95*len(durations))-1] if durations else None)


def history(availability, host, hours, now=None):
    host = hostname(host)
    if type(hours) is not int or hours not in WINDOWS:
        raise ValueError('Período inválido. Use 1h, 24h, 7d ou 30d.')
    end = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    start = end - timedelta(hours=hours)
    count = WINDOWS[hours]
    width = (end-start)/count
    with availability.connect(availability.db) as c:
        c.execute('BEGIN')
        if not c.execute('SELECT 1 FROM availability_monitors WHERE host=?', (host,)).fetchone():
            raise KeyError('Monitor não encontrado')
        rows = [dict(r) for r in c.execute('''SELECT id,created_at,status,http,duration_ms,source
                 FROM availability_runs WHERE host=? AND created_at>=? AND created_at<=?
                 ORDER BY created_at,id''', (host,instant(start),instant(end)))]
    groups = [[] for _ in range(count)]
    for row in rows:
        point = datetime.fromisoformat(row['created_at'])
        index = min(count-1, int((point-start)/width))
        groups[index].append(row)
    buckets = [dict(start=instant(start+i*width), end=instant(start+(i+1)*width),
                    **summarize(group)) for i,group in enumerate(groups)]
    return dict(host=host, hours=hours, start=instant(start), end=instant(end),
                summary=summarize(rows), buckets=buckets,
                empty_buckets=sum(not b['total'] for b in buckets),
                recent=list(reversed(rows[-100:])))
