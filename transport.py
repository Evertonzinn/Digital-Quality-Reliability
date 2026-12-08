"""Read-only DNS/TLS observations, derived from existing HTTPS executions."""
import json
import math
from datetime import datetime, timezone
from availability import hostname


def expiry(not_after, now):
    seconds = (datetime.fromisoformat(not_after) - now).total_seconds()
    risk = 'EXPIRED' if seconds <= 0 else 'CRITICAL' if seconds <= 7*86400 else 'WARNING' if seconds <= 30*86400 else 'VALID'
    return {'days_remaining': math.floor(seconds/86400), 'risk': risk}


def transport_history(availability, host, now=None):
    host = hostname(host)
    now = now or datetime.now(timezone.utc)
    with availability.connect(availability.db) as c:
        c.execute('BEGIN')
        if not c.execute('SELECT 1 FROM availability_monitors WHERE host=?', (host,)).fetchone():
            raise KeyError('Monitor não encontrado')
        latest = c.execute('SELECT id,created_at,status,ip FROM availability_runs WHERE host=? ORDER BY id DESC LIMIT 1', (host,)).fetchone()
        rows = c.execute('SELECT r.id,r.created_at,t.evidence FROM availability_runs r JOIN availability_transport t ON t.run_id=r.id WHERE r.host=? ORDER BY r.id', (host,)).fetchall()
    dns = tls = latest_error = None
    changes = []
    for row in rows:
        observed = json.loads(row['evidence'])
        ref = {'run_id': row['id'], 'observed_at': row['created_at']}
        addresses = observed.get('dns')
        if addresses:
            addresses = sorted(set(addresses))
            if dns and dns['addresses'] != addresses:
                changes.append({**ref,'kind':'DNS','before':dns['addresses'],'after':addresses})
            dns = {**ref,'addresses':addresses}
        cert = observed.get('tls')
        if cert:
            if tls and tls['fingerprint'] != cert['fingerprint']:
                changes.append({**ref,'kind':'TLS','before':tls['fingerprint'],'after':cert['fingerprint']})
            tls = {**ref,**cert}
        if observed.get('tls_error'):
            latest_error = {**ref,**observed['tls_error']}
    if tls:
        tls.update(expiry(tls['not_after'],now))
    last = dict(latest) if latest else None
    return {'host':host,'evaluated_at':now.isoformat(timespec='seconds'),'latest_run':last,
            'dns':dns,'tls':tls,'tls_error':latest_error,
            'change_count':len(changes),'changes':list(reversed(changes[-50:])),
            'observations':len(rows)}
