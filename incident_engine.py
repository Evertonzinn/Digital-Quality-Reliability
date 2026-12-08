"""Evidence-driven HTTPS incidents. Called inside the measurement transaction."""
from datetime import datetime

POLICIES = {'HTTPS_FAILURE': (2, 2, 'HIGH'), 'LATENCY': (3, 2, 'MEDIUM')}
FAILURES = {'HTTP_ERROR', 'TLS_ERROR', 'NETWORK_ERROR', 'TIMEOUT'}


def initialize(c):
    c.execute('''CREATE TABLE IF NOT EXISTS https_incidents (
        id INTEGER PRIMARY KEY, host TEXT NOT NULL REFERENCES availability_monitors(host),
        kind TEXT NOT NULL CHECK(kind IN ('HTTPS_FAILURE','LATENCY')),
        severity TEXT NOT NULL CHECK(severity IN ('HIGH','MEDIUM')),
        state TEXT NOT NULL CHECK(state IN ('OPEN','ACK','RESOLVED')),
        first_run INTEGER NOT NULL REFERENCES availability_runs(id),
        confirmed_run INTEGER NOT NULL REFERENCES availability_runs(id),
        last_run INTEGER NOT NULL REFERENCES availability_runs(id),
        recovery_run INTEGER REFERENCES availability_runs(id),
        resolved_run INTEGER REFERENCES availability_runs(id),
        acknowledged_at TEXT,
        CHECK((state='RESOLVED')=(resolved_run IS NOT NULL)),
        CHECK((recovery_run IS NULL)=(resolved_run IS NULL)))''')
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS https_one_active ON https_incidents(host,kind) WHERE state IN ('OPEN','ACK')")
    c.execute('''CREATE TABLE IF NOT EXISTS https_streaks (
        host TEXT NOT NULL REFERENCES availability_monitors(host), kind TEXT NOT NULL,
        direction TEXT NOT NULL CHECK(direction IN ('BAD','GOOD','UNKNOWN')),
        count INTEGER NOT NULL CHECK(count>=0), first_run INTEGER NOT NULL REFERENCES availability_runs(id),
        last_run INTEGER NOT NULL REFERENCES availability_runs(id), PRIMARY KEY(host,kind))''')


def reset(c, host):
    c.execute('DELETE FROM https_streaks WHERE host=?', (host,))


def classify(kind, run):
    status = run['status']
    if kind == 'HTTPS_FAILURE':
        return 'BAD' if status in FAILURES else 'GOOD' if status == 'OK' else 'UNKNOWN'
    if status != 'OK':
        return 'UNKNOWN'
    ms = run['duration_ms']
    return 'BAD' if ms >= 1000 else 'GOOD' if ms < 800 else 'UNKNOWN'


def elapsed(a, b):
    return (datetime.fromisoformat(b)-datetime.fromisoformat(a)).total_seconds()


def observe(c, run):
    host, rid = run['host'], run['id']
    schedule = c.execute('SELECT interval_minutes FROM availability_schedules WHERE host=?',(host,)).fetchone()
    max_gap = max(120, 2*schedule[0]*60+30) if schedule else 900
    for kind, (open_count, close_count, severity) in POLICIES.items():
        direction = classify(kind, run)
        prior = c.execute('''SELECT s.*,r.created_at FROM https_streaks s JOIN availability_runs r ON r.id=s.last_run WHERE s.host=? AND s.kind=?''',(host,kind)).fetchone()
        if prior and prior['last_run'] >= rid:
            continue
        consecutive = prior and direction != 'UNKNOWN' and prior['direction']==direction and 0<=elapsed(prior['created_at'],run['created_at'])<=max_gap
        count = prior['count']+1 if consecutive else int(direction!='UNKNOWN')
        first = prior['first_run'] if consecutive else rid
        c.execute('''INSERT INTO https_streaks VALUES (?,?,?,?,?,?) ON CONFLICT(host,kind) DO UPDATE SET direction=excluded.direction,count=excluded.count,first_run=excluded.first_run,last_run=excluded.last_run''',(host,kind,direction,count,first,rid))
        incident=c.execute("SELECT id FROM https_incidents WHERE host=? AND kind=? AND state IN ('OPEN','ACK')",(host,kind)).fetchone()
        if incident:
            c.execute('UPDATE https_incidents SET last_run=? WHERE id=?',(rid,incident['id']))
            if direction=='GOOD' and count>=close_count:
                c.execute("UPDATE https_incidents SET state='RESOLVED',recovery_run=?,resolved_run=? WHERE id=?",(first,rid,incident['id']))
        elif direction=='BAD' and count>=open_count:
            c.execute("INSERT INTO https_incidents(host,kind,severity,state,first_run,confirmed_run,last_run) VALUES (?,?,?,'OPEN',?,?,?)",(host,kind,severity,first,rid,rid))


def acknowledge(c, iid, stamp):
    if type(iid) is not int or iid < 1:
        raise ValueError('Incidente inválido.')
    if not c.execute("UPDATE https_incidents SET state='ACK',acknowledged_at=? WHERE id=? AND state='OPEN'",(stamp,iid)).rowcount:
        raise ValueError('Incidente HTTPS não está aberto.')


def snapshot(c):
    rows=c.execute('''SELECT i.*,m.name,m.state AS monitor_state,f.created_at AS first_at,
      a.created_at AS confirmed_at,a.status AS confirmed_status,a.http AS confirmed_http,a.duration_ms AS confirmed_ms,
      l.created_at AS last_at,l.status AS last_status,l.http AS last_http,l.duration_ms AS last_ms,
      r.created_at AS recovery_at,z.created_at AS resolved_at
      FROM https_incidents i JOIN availability_monitors m ON m.host=i.host
      JOIN availability_runs f ON f.id=i.first_run JOIN availability_runs a ON a.id=i.confirmed_run
      JOIN availability_runs l ON l.id=i.last_run LEFT JOIN availability_runs r ON r.id=i.recovery_run
      LEFT JOIN availability_runs z ON z.id=i.resolved_run
      ORDER BY CASE i.state WHEN 'RESOLVED' THEN 1 ELSE 0 END,i.id DESC LIMIT 200''').fetchall()
    items=[]
    for row in rows:
        i=dict(row)
        i['observed_span_seconds']=max(0, int(elapsed(i['first_at'],i['recovery_at'] or i['last_at'])))
        items.append(i)
    counts={r[0]:r[1] for r in c.execute('SELECT state,count(*) FROM https_incidents GROUP BY state')}
    return {'items':items,'active_count':counts.get('OPEN',0)+counts.get('ACK',0),'resolved_count':counts.get('RESOLVED',0),'total':sum(counts.values())}
