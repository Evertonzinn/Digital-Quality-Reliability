import json
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer

import availability as a
from server import Store, Handler


def records(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (ip, 443)) for ip in ips]


class ProbeTests(unittest.TestCase):
    def test_hostname_policy(self):
        self.assertEqual(a.hostname('EXAMPLE.COM'), 'example.com')
        for h in [None, 'https://example.com', 'example.com:443', 'example.com/a', 'example.com@evil.com', '127.0.0.1', 'localhost', 'host.local', 'host.internal', 'a..com', 'example.com.', 'example.com\n']:
            with self.subTest(host=h), self.assertRaises(ValueError):
                a.hostname(h)

    def test_dns_blocks_non_public_and_mixed(self):
        for ip in ['127.0.0.1','10.0.0.1','172.16.0.1','192.168.1.1','169.254.169.254','100.64.0.1','224.1.2.3','240.0.0.1','0.0.0.0','192.0.2.1']:
            with self.subTest(ip=ip), patch('availability.socket.getaddrinfo', return_value=records('8.8.8.8', ip)), patch('availability.PinnedHTTPS') as conn:
                self.assertEqual(a.probe('example.com')['status'], 'BLOCKED')
                conn.assert_not_called()

    def test_tls_pins_numeric_address_and_hostname(self):
        with patch('availability.socket.socket') as sock, patch('availability.ssl.create_default_context') as ctx:
            conn = a.PinnedHTTPS('example.com', '8.8.8.8')
            conn.connect()
            sock.return_value.connect.assert_called_once_with(('8.8.8.8',443))
            ctx.return_value.wrap_socket.assert_called_once_with(sock.return_value,server_hostname='example.com')

    def test_status_codes_and_no_redirect_or_body(self):
        for code, expected in [(200,'OK'),(204,'OK'),(301,'REDIRECT'),(403,'HTTP_ERROR'),(405,'HTTP_ERROR'),(503,'HTTP_ERROR')]:
            with self.subTest(code=code), patch('availability.socket.getaddrinfo', return_value=records('8.8.8.8')), patch('availability.PinnedHTTPS') as factory:
                conn=factory.return_value; response=conn.getresponse.return_value.__enter__.return_value; response.status=code
                result=a.probe('example.com')
                self.assertEqual((result['status'], result['http'], result['ip']), (expected,code,'8.8.8.8'))
                factory.assert_called_once_with('example.com','8.8.8.8')
                conn.request.assert_called_once(); self.assertEqual(conn.request.call_args.args,('HEAD','/'))
                response.read.assert_not_called(); conn.close.assert_called_once()

    def test_network_tls_and_timeout(self):
        for err,expected in [(ssl.SSLCertVerificationError('bad cert'),'TLS_ERROR'),(TimeoutError(),'TIMEOUT'),(OSError(),'NETWORK_ERROR')]:
            with self.subTest(expected=expected),patch('availability.public_ipv4',return_value='8.8.8.8'),patch('availability.PinnedHTTPS') as factory:
                factory.return_value.request.side_effect=err
                self.assertEqual(a.probe('example.com')['status'],expected)
        with patch('availability.subprocess.run',side_effect=subprocess.TimeoutExpired('probe',10)) as run:
            self.assertEqual(a.bounded_probe('example.com')['status'],'TIMEOUT')
            self.assertEqual(run.call_args.kwargs['timeout'],10)


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Path(self.tmp.name)/'db.sqlite3'
        self.store=Store(self.db,'http://127.0.0.1:12345',['example.com'])
    def tearDown(self): self.tmp.cleanup()

    def test_allowlist_persistence_and_cooldown(self):
        with patch('availability.bounded_probe',return_value={'status':'OK','http':200,'ip':'8.8.8.8','duration_ms':23}) as probe:
            with self.assertRaises(ValueError): self.store.availability.run('other.com')
            probe.assert_not_called()
            r=self.store.availability.run('example.com'); self.assertEqual(r['status'],'OK')
            with self.assertRaises(ValueError): self.store.availability.run('example.com')
            probe.assert_called_once_with('example.com')
        new=Store(self.db,'http://127.0.0.1:12345')
        self.assertEqual(new.availability.snapshot()['hosts'],['example.com'])
        with patch('availability.bounded_probe') as probe:
            with self.assertRaises(ValueError): new.availability.run('example.com')
            probe.assert_not_called()
        self.assertEqual(new.availability.snapshot()['runs'],[r])
        self.assertEqual(new.snapshot()['runs'],[])

    def test_api_allowlist_and_origin(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store; thread=threading.Thread(target=srv.serve_forever,daemon=True); thread.start()
            base=f'http://127.0.0.1:{srv.server_port}'; op=build_opener(ProxyHandler({}))
            def request(path,data=None,origin=None):
                headers={'Content-Type':'application/json'} if data is not None else {}
                if origin: headers['Origin']=origin
                with op.open(Request(base+path,data=json.dumps(data).encode() if data is not None else None,headers=headers),timeout=5) as r: return json.load(r)
            try:
                self.assertEqual(request('/api/availability')['hosts'],['example.com'])
                with patch('availability.bounded_probe',return_value={'status':'OK','http':204,'ip':'8.8.8.8','duration_ms':4}) as probe:
                    for host,origin,code in [('other.com',None,400),('example.com','https://evil.example',403)]:
                        with self.assertRaises(HTTPError) as cm: request('/api/availability/run',{'host':host},origin)
                        self.assertEqual(cm.exception.code,code)
                    probe.assert_not_called()
                    self.assertEqual(request('/api/availability/run',{'host':'example.com'})['result']['http'],204)
                    self.assertEqual(len(request('/api/availability')['runs']),1)
            finally: srv.shutdown(); thread.join()
