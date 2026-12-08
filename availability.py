"""Opt-in HTTPS HEAD check. Public HTTPS root only; no redirects, credentials or response bodies."""
import hashlib
if __name__ != "__main__":
    import incident_engine
    import notifications
    import billing
import http.client
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATES = {'OK', 'REDIRECT', 'HTTP_ERROR', 'TLS_ERROR', 'NETWORK_ERROR', 'BLOCKED', 'TIMEOUT', 'INCONCLUSIVE'}


def hostname(value):
    if not isinstance(value, str) or len(value) > 253:
        raise ValueError('Informe um domínio DNS público, sem URL.')
    value = value.lower()
    labels = value.split('.')
    if len(labels) < 2 or not re.fullmatch(r'[a-z][a-z0-9-]*', labels[-1]) or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p) for p in labels):
        raise ValueError('Informe um domínio DNS público, sem URL, porta ou caminho.')
    if labels[-1] in {'local', 'localhost', 'internal', 'home', 'lan', 'test', 'invalid', 'onion', 'arpa'}:
        raise ValueError('Domínio não permitido.')
    return value


def public_ipv4(host, evidence=None):
    # IPv4 only in this increment; reject mixed public/private A records.
    records = socket.getaddrinfo(host + '.', 443, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    addresses = sorted({r[4][0] for r in records})
    if not addresses:
        raise OSError('Nenhum endereço IPv4')
    for value in addresses:
        ip = ipaddress.IPv4Address(value)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_private:
            raise ValueError('Resolução para endereço IPv4 não público.')
    if len(addresses) > 64:
        raise ValueError('Conjunto de endereços excede o limite.')
    if evidence is not None:
        evidence['dns'] = addresses
    return addresses[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, port=443, timeout=4, context=ssl.create_default_context())
        self.address = address
        self.tls_evidence = None
        self.phase_ms = {}

    def connect(self):
        # Numeric IPv4 socket; no second DNS lookup. TLS validates the original name.
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            raw.settimeout(self.timeout)
            started = time.monotonic()
            raw.connect((self.address, 443))
            self.phase_ms['tcp_ms'] = elapsed_ms(started)
            started = time.monotonic()
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            self.phase_ms['tls_ms'] = elapsed_ms(started)
            self.tls_evidence = certificate_evidence(self.sock)
        except BaseException:
            raw.close()
            raise


def certificate_evidence(sock):
    """Only metadata from a successful, hostname-validated TLS handshake."""
    try:
        cert = sock.getpeercert()
        der = sock.getpeercert(binary_form=True)
        if not isinstance(cert, dict) or not isinstance(der, bytes) or not der:
            return None
        issuer = ', '.join(f'{key}={value}' for group in cert.get('issuer', ()) for key, value in group)[:2048]
        subject = ', '.join(f'{key}={value}' for group in cert.get('subject', ()) for key, value in group)[:2048]
        def iso(key):
            return datetime.fromtimestamp(ssl.cert_time_to_seconds(cert[key]), timezone.utc).isoformat(timespec='seconds')
        return {'issuer': issuer, 'subject': subject, 'not_before': iso('notBefore'),
                'not_after': iso('notAfter'), 'protocol': sock.version(),
                'fingerprint': hashlib.sha256(der).hexdigest()}
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        # Missing metadata must not turn a successful TLS connection into a failure.
        return None


def elapsed_ms(started):
    return round((time.monotonic()-started)*1000, 3)


def probe(host):
    started = time.monotonic()
    address = code = None
    conn = None
    evidence = {}
    timings = {}
    try:
        host = hostname(host)
        phase_start = time.monotonic()
        address = public_ipv4(host, evidence)
        timings['dns_ms'] = elapsed_ms(phase_start)
        conn = PinnedHTTPS(host, address)
        conn.connect()
        phase_start = time.monotonic()
        conn.request('HEAD', '/', headers={'User-Agent': 'DQR-Availability/0.11', 'Connection': 'close', 'Accept': '*/*'})
        with conn.getresponse() as response:
            code = response.status
            timings['headers_ms'] = elapsed_ms(phase_start)
        if 200 <= code < 300:
            state = 'OK'
        elif 300 <= code < 400:
            state = 'REDIRECT'
        elif 400 <= code < 600:
            state = 'HTTP_ERROR'
        else:
            state = 'INCONCLUSIVE'
    except ssl.SSLCertVerificationError as exc:
        state = 'TLS_ERROR'
        evidence['tls_error'] = {'code': getattr(exc, 'verify_code', None), 'message': str(getattr(exc, 'verify_message', exc))[:512]}
    except ssl.SSLError:
        state = 'TLS_ERROR'
    except ValueError:
        state = 'BLOCKED'
    except TimeoutError:
        state = 'TIMEOUT'
    except (OSError, http.client.HTTPException):
        state = 'NETWORK_ERROR'
    finally:
        if conn is not None:
            phases = getattr(conn, 'phase_ms', None)
            if isinstance(phases, dict):
                timings.update(phases)
            tls = getattr(conn, 'tls_evidence', None)
            if isinstance(tls, dict):
                evidence['tls'] = tls
            conn.close()
    if timings:
        evidence['timings'] = timings
    return {'status': state, 'http': code, 'ip': address, 'duration_ms': round((time.monotonic()-started)*1000), 'evidence': evidence}


def bounded_probe(host):
    started = time.monotonic()
    fallback = {'status': 'INCONCLUSIVE', 'http': None, 'ip': None, 'duration_ms': 0}
    try:
        result = subprocess.run([sys.executable, '-I', str(ROOT/'availability.py'), host], capture_output=True, text=True, timeout=10, check=True)
        data = json.loads(result.stdout)
        if isinstance(data, dict) and data.get('status') in STATES:
            return data
    except subprocess.TimeoutExpired:
        fallback['status'] = 'TIMEOUT'
    except (OSError, subprocess.CalledProcessError, ValueError):
        pass
    fallback['duration_ms'] = round((time.monotonic()-started)*1000)
    return fallback


def monitor_host(value):
    # Accept a public DNS name or a root HTTPS URL; never an arbitrary request target.
    if not isinstance(value, str) or len(value) > 262:
        raise ValueError('Informe uma URL HTTPS na raiz do domínio.')
    value = value.strip()
    match = re.fullmatch(r'(?:https://)?([a-zA-Z0-9.-]+)\/?', value, re.IGNORECASE)
    if not match:
        raise ValueError('Use https://dominio.com.br, sem porta, caminho, query ou credenciais.')
    return hostname(match[1])


def monitor_name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or not value.strip().isprintable():
        raise ValueError('Informe um nome válido de até 80 caracteres.')
    return value.strip()


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class Availability:
    MAX_ACTIVE = 20
    MAX_MONITORS = 100
    INTERVALS = (0, 1, 5, 15, 30, 60)
    MAX_RUNS = 10000

    def __init__(self, db, connect, hosts=()):
        self.db, self.connect = db, connect
        hosts = tuple(dict.fromkeys(hostname(h) for h in hosts))
        if len(hosts) > self.MAX_ACTIVE:
            raise ValueError('Limite de 20 monitores ativos.')
        self.lock = threading.Lock()
        self.last = {}
        with connect(db) as c:
            c.execute('''CREATE TABLE IF NOT EXISTS availability_runs (
                id INTEGER PRIMARY KEY, host TEXT NOT NULL, created_at TEXT NOT NULL,
                status TEXT NOT NULL, http INTEGER, ip TEXT, duration_ms INTEGER NOT NULL)''')
            c.execute('CREATE INDEX IF NOT EXISTS availability_host_idx ON availability_runs(host,id DESC)')
            c.execute('''CREATE TABLE IF NOT EXISTS availability_monitors (
                host TEXT PRIMARY KEY, name TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('ACTIVE','PAUSED','ARCHIVED')),
                authorized_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                CHECK(state != 'ACTIVE' OR authorized_at IS NOT NULL))''')
            c.execute('BEGIN IMMEDIATE')
            if 'source' not in {r['name'] for r in c.execute('PRAGMA table_info(availability_runs)')}:
                c.execute("ALTER TABLE availability_runs ADD COLUMN source TEXT NOT NULL DEFAULT 'MANUAL' CHECK(source IN ('MANUAL','SCHEDULED'))")
            c.execute('''CREATE TABLE IF NOT EXISTS availability_schedules (
                host TEXT PRIMARY KEY REFERENCES availability_monitors(host),
                interval_minutes INTEGER NOT NULL CHECK(interval_minutes IN (1,5,15,30,60)),
                next_due INTEGER)''')
            c.execute('''CREATE TABLE IF NOT EXISTS availability_transport (
                run_id INTEGER PRIMARY KEY REFERENCES availability_runs(id),
                evidence TEXT NOT NULL)''')
            billing.initialize(c)
            incident_engine.initialize(c)
            notifications.initialize(c)
            from conversion import initialize as initialize_conversion
            initialize_conversion(c)
            for host in hosts:
                # CLI is a compatibility import, not an override of an existing pause/archive.
                if not c.execute('SELECT 1 FROM availability_monitors WHERE host=?', (host,)).fetchone():
                    self._check_capacity(c, new=True, activate=True)
                    stamp = timestamp()
                    c.execute('INSERT INTO availability_monitors VALUES (?,?,?,?,?,?)',
                              (host, host[:80], 'ACTIVE', stamp, stamp, stamp))
            # Historical runs from 0.3 are preserved, but never silently grant authority.
            c.execute('''INSERT OR IGNORE INTO availability_monitors(host,name,state,authorized_at,created_at,updated_at)
                         SELECT host,substr(host,1,80),'PAUSED',NULL,min(created_at),max(created_at)
                         FROM availability_runs GROUP BY host''')

    def _check_capacity(self, c, *, new=False, activate=False):
        if new and c.execute('SELECT count(*) FROM availability_monitors').fetchone()[0] >= self.MAX_MONITORS:
            raise ValueError('Limite de 100 monitores cadastrados, incluindo arquivados.')
        if activate: billing.check_activation(c)
        if activate and c.execute("SELECT count(*) FROM availability_monitors WHERE state='ACTIVE'").fetchone()[0] >= self.MAX_ACTIVE:
            raise ValueError('Limite de 20 monitores ativos. Pause outro monitor primeiro.')

    def snapshot(self):
        with self.connect(self.db) as c:
            c.execute('BEGIN')
            monitors = [dict(r) for r in c.execute("SELECT * FROM availability_monitors ORDER BY CASE state WHEN 'ACTIVE' THEN 0 WHEN 'PAUSED' THEN 1 ELSE 2 END, name COLLATE NOCASE, host")]
            rows = [dict(r) for r in c.execute('SELECT * FROM availability_runs ORDER BY id DESC LIMIT 100')]
            latest = {r['host']: dict(r) for r in c.execute(
                'SELECT r.* FROM availability_runs r JOIN (SELECT host,max(id) AS last_id FROM availability_runs GROUP BY host) latest ON r.id=latest.last_id')}
            schedules = {r['host']: r for r in c.execute('SELECT * FROM availability_schedules')}
            for m in monitors:
                schedule = schedules.get(m['host'])
                m['interval_minutes'] = schedule['interval_minutes'] if schedule else 0
                due = schedule['next_due'] if schedule and m['state']=='ACTIVE' else None
                m['next_run_at'] = datetime.fromtimestamp(due, timezone.utc).isoformat(timespec='seconds') if due is not None else None
            return {'monitors': monitors, 'hosts': [m['host'] for m in monitors if m['state']=='ACTIVE'], 'runs': rows, 'latest': latest,
                    'active_limit': billing.contract(c)['monitor_limit'], 'run_count': c.execute('SELECT count(*) FROM availability_runs').fetchone()[0], 'run_limit': self.MAX_RUNS, 'https_incidents': incident_engine.snapshot(c), 'notifications': notifications.snapshot(c,db=self.db)}

    def create(self, name, url, authorized):
        host, name = monitor_host(url), monitor_name(name)
        if authorized is not True:
            raise ValueError('Confirme a autorização para monitorar este domínio.')
        with self.lock, self.connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM availability_monitors WHERE host=?', (host,)).fetchone():
                raise ValueError('Domínio já cadastrado. Edite ou reative o monitor existente.')
            self._check_capacity(c, new=True, activate=True)
            stamp = timestamp()
            c.execute('INSERT INTO availability_monitors VALUES (?,?,?,?,?,?)', (host,name,'ACTIVE',stamp,stamp,stamp))
        return host

    def rename(self, host, name):
        host, name = hostname(host), monitor_name(name)
        with self.lock, self.connect(self.db) as c:
            if not c.execute('UPDATE availability_monitors SET name=?,updated_at=? WHERE host=?', (name,timestamp(),host)).rowcount:
                raise KeyError('Monitor não encontrado')

    def set_state(self, host, state, authorized=False):
        host = hostname(host)
        if state not in ('ACTIVE','PAUSED','ARCHIVED'):
            raise ValueError('Estado inválido.')
        if state == 'ACTIVE' and authorized is not True:
            raise ValueError('Confirme novamente a autorização para monitorar este domínio.')
        with self.lock, self.connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT state,authorized_at FROM availability_monitors WHERE host=?', (host,)).fetchone()
            if not row:
                raise KeyError('Monitor não encontrado')
            if row['state'] == 'ARCHIVED' and state == 'PAUSED':
                raise ValueError('Reative o monitor arquivado antes de pausá-lo.')
            if row['state'] == state:
                return
            if state == 'ACTIVE':
                self._check_capacity(c, activate=True)
            stamp = timestamp()
            c.execute('UPDATE availability_monitors SET state=?,authorized_at=?,updated_at=? WHERE host=?',
                      (state, stamp if state=='ACTIVE' else row['authorized_at'], stamp, host))
            incident_engine.reset(c, host)
            if state != 'ACTIVE':
                from conversion import cancel_host
                cancel_host(c,host)
                c.execute("UPDATE notification_outbox SET state='CANCELLED',reason='MONITOR_INACTIVE',finished=? WHERE host=? AND state='QUEUED'",(int(time.time()),host))
            c.execute("UPDATE availability_schedules SET next_due=CASE WHEN ?='ACTIVE' THEN ?+interval_minutes*60 ELSE NULL END WHERE host=?",
                      (state, int(time.time()), host))

    def configure_schedule(self, host, interval_minutes):
        host = hostname(host)
        if type(interval_minutes) is not int or interval_minutes not in self.INTERVALS:
            raise ValueError('Intervalo inválido. Use manual, 1, 5, 15, 30 ou 60 minutos.')
        with self.lock, self.connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT state FROM availability_monitors WHERE host=?', (host,)).fetchone()
            if not row:
                raise KeyError('Monitor não encontrado')
            if row['state'] == 'ARCHIVED':
                raise ValueError('Reative o monitor arquivado antes de configurar o agendamento.')
            incident_engine.reset(c, host)
            if interval_minutes == 0:
                c.execute('DELETE FROM availability_schedules WHERE host=?', (host,))
            else:
                due = int(time.time())+interval_minutes*60 if row['state']=='ACTIVE' else None
                c.execute('INSERT INTO availability_schedules(host,interval_minutes,next_due) VALUES (?,?,?) ON CONFLICT(host) DO UPDATE SET interval_minutes=excluded.interval_minutes,next_due=excluded.next_due', (host,interval_minutes,due))

    def acknowledge_incident(self, iid):
        with self.lock, self.connect(self.db) as c:
            incident_engine.acknowledge(c, iid, timestamp())

    def next_due_host(self):
        with self.connect(self.db) as c:
            if not billing.can_probe(c): return None
            if c.execute('SELECT count(*) FROM availability_runs').fetchone()[0] >= self.MAX_RUNS:
                return None
            row = c.execute("SELECT s.host FROM availability_schedules s JOIN availability_monitors m ON m.host=s.host WHERE m.state='ACTIVE' AND s.next_due<=? ORDER BY s.next_due,s.host LIMIT 1", (int(time.time()),)).fetchone()
            return row['host'] if row else None

    def run(self, host, *, scheduled=False):
        host = hostname(host)
        if not self.lock.acquire(blocking=False):
            raise ValueError('Outra operação de monitoramento está em execução.')
        try:
            with self.connect(self.db) as c:
                row = c.execute('SELECT state FROM availability_monitors WHERE host=?', (host,)).fetchone()
                if not row or row['state'] != 'ACTIVE':
                    raise ValueError('Monitor não autorizado ou inativo.')
                if scheduled and not c.execute('SELECT 1 FROM availability_schedules WHERE host=? AND next_due<=?', (host,int(time.time()))).fetchone():
                    raise ValueError('Monitor sem execução agendada vencida.')
                if c.execute('SELECT COUNT(*) FROM availability_runs').fetchone()[0] >= self.MAX_RUNS:
                    raise ValueError('Limite de 10.000 verificações atingido.')
                prior = c.execute('SELECT created_at FROM availability_runs WHERE host=? ORDER BY id DESC LIMIT 1', (host,)).fetchone()
            # Persist the interval across restarts, in addition to the monotonic process guard.
            if time.monotonic()-self.last.get(host, float('-inf')) < 15 or (prior and (datetime.now(timezone.utc)-datetime.fromisoformat(prior['created_at'])).total_seconds() < 15):
                raise ValueError('Aguarde 15 segundos entre verificações do mesmo domínio.')
            with self.connect(self.db) as c:
                c.execute('BEGIN IMMEDIATE')
                billing.reserve(c)
            self.last[host] = time.monotonic()
            result = bounded_probe(host)
            evidence = result.pop('evidence', None)
            result.update(host=host, created_at=timestamp(), source='SCHEDULED' if scheduled else 'MANUAL')
            with self.connect(self.db) as c:
                result['id'] = c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms,source) VALUES (?,?,?,?,?,?,?)', tuple(result[k] for k in ('host','created_at','status','http','ip','duration_ms','source'))).lastrowid
                if evidence:
                    c.execute('INSERT INTO availability_transport(run_id,evidence) VALUES (?,?)', (result['id'],json.dumps(evidence,ensure_ascii=False)))
                incident_engine.observe(c, result)
                c.execute('UPDATE availability_schedules SET next_due=?+interval_minutes*60 WHERE host=?', (int(time.time()),host))
            return result
        finally:
            self.lock.release()


if __name__ == '__main__':
    print(json.dumps(probe(sys.argv[1])))
