"""Opt-in HTTPS HEAD check. No redirects, user URLs, credentials or response bodies."""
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


def public_ipv4(host):
    # IPv4 only in this increment; reject mixed public/private A records.
    records = socket.getaddrinfo(host + '.', 443, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    addresses = sorted({r[4][0] for r in records})
    if not addresses:
        raise OSError('Nenhum endereço IPv4')
    for value in addresses:
        ip = ipaddress.IPv4Address(value)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_private:
            raise ValueError('Resolução para endereço IPv4 não público.')
    return addresses[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, port=443, timeout=4, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        # Numeric IPv4 socket; no second DNS lookup. TLS validates the original name.
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            raw.settimeout(self.timeout)
            raw.connect((self.address, 443))
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def probe(host):
    started = time.monotonic()
    address = code = None
    conn = None
    try:
        host = hostname(host)
        address = public_ipv4(host)
        conn = PinnedHTTPS(host, address)
        conn.request('HEAD', '/', headers={'User-Agent': 'DQR-Availability/0.3', 'Connection': 'close', 'Accept': '*/*'})
        with conn.getresponse() as response:
            code = response.status
        if 200 <= code < 300:
            state = 'OK'
        elif 300 <= code < 400:
            state = 'REDIRECT'
        elif 400 <= code < 600:
            state = 'HTTP_ERROR'
        else:
            state = 'INCONCLUSIVE'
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
            conn.close()
    return {'status': state, 'http': code, 'ip': address, 'duration_ms': round((time.monotonic()-started)*1000)}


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


class Availability:
    def __init__(self, db, connect, hosts=()):
        self.db, self.connect = db, connect
        self.hosts = tuple(dict.fromkeys(hostname(h) for h in hosts))
        if len(self.hosts) > 20:
            raise ValueError('Limite de 20 domínios autorizados.')
        self.lock = threading.Lock()
        self.last = {}
        with connect(db) as c:
            c.execute('''CREATE TABLE IF NOT EXISTS availability_runs (
                id INTEGER PRIMARY KEY, host TEXT NOT NULL, created_at TEXT NOT NULL,
                status TEXT NOT NULL, http INTEGER, ip TEXT, duration_ms INTEGER NOT NULL)''')
            c.execute('CREATE INDEX IF NOT EXISTS availability_host_idx ON availability_runs(host,id DESC)')

    def snapshot(self):
        with self.connect(self.db) as c:
            rows = [dict(r) for r in c.execute('SELECT * FROM availability_runs ORDER BY id DESC LIMIT 100')]
            latest = {}
            for host in self.hosts:
                row = c.execute('SELECT * FROM availability_runs WHERE host=? ORDER BY id DESC LIMIT 1', (host,)).fetchone()
                if row is not None:
                    latest[host] = dict(row)
        return {'hosts': list(self.hosts), 'runs': rows, 'latest': latest}

    def run(self, host):
        host = hostname(host)
        if host not in self.hosts:
            raise ValueError('Domínio não autorizado na inicialização.')
        if not self.lock.acquire(blocking=False):
            raise ValueError('Outra verificação HTTPS está em execução.')
        try:
            if time.monotonic()-self.last.get(host, float('-inf')) < 15:
                raise ValueError('Aguarde 15 segundos entre verificações do mesmo domínio.')
            with self.connect(self.db) as c:
                if c.execute('SELECT COUNT(*) FROM availability_runs').fetchone()[0] >= 10000:
                    raise ValueError('Limite de 10.000 verificações atingido.')
            self.last[host] = time.monotonic()
            result = bounded_probe(host)
            result.update(host=host, created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
            with self.connect(self.db) as c:
                result['id'] = c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms) VALUES (?,?,?,?,?,?)', tuple(result[k] for k in ('host','created_at','status','http','ip','duration_ms'))).lastrowid
            return result
        finally:
            self.lock.release()


if __name__ == '__main__':
    print(json.dumps(probe(sys.argv[1])))
