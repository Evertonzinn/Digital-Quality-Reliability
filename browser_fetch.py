"""Bounded, same-origin GET broker subprocess. Never follows redirects or forwards credentials."""
import base64
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from availability import hostname, public_ipv4, PinnedHTTPS

MAX_BODY = 2 * 1024 * 1024


def request_target(host, url):
    host = hostname(host)
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url) or '\\' in url:
        raise ValueError('URL inválida')
    u = urlsplit(url)
    if u.scheme != 'https' or u.netloc.lower() != host or u.fragment:
        raise ValueError('Origem não autorizada')
    path = u.path or '/'
    if not path.startswith('/') or path.startswith('//'):
        raise ValueError('Caminho inválido')
    return path + ('?' + u.query if u.query else '')


def fetch(host, url):
    path = request_target(host, url)
    conn = PinnedHTTPS(host, public_ipv4(host))
    try:
        conn.request('GET', path, headers={'User-Agent': 'DQR-Browser/0.10', 'Accept-Encoding': 'identity', 'Connection': 'close'})
        with conn.getresponse() as r:
            if 300 <= r.status < 400:
                return {'error': 'REDIRECT_BLOCKED'}
            if r.status < 200 or r.status > 599 or r.getheader('Content-Encoding', 'identity').lower() != 'identity':
                return {'error': 'UNSUPPORTED_RESPONSE'}
            body = r.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                return {'error': 'RESOURCE_LIMIT'}
            headers = {k: v for k in ('content-type', 'content-security-policy', 'x-content-type-options', 'cross-origin-resource-policy') if (v := r.getheader(k)) is not None and len(v) <= 8192 and '\n' not in v and '\r' not in v}
            return {'status': r.status, 'headers': headers, 'body': base64.b64encode(body).decode('ascii')}
    finally:
        conn.close()


if __name__ == '__main__':
    try:
        print(json.dumps(fetch(sys.argv[1], sys.argv[2])))
    except Exception:
        print(json.dumps({'error': 'FETCH_FAILED'}))
