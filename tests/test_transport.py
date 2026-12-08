import hashlib
import json
import socket
import ssl
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler
from http.server import ThreadingHTTPServer

import availability as a
from server import Store, Handler, connect
from transport import expiry, transport_history

NOW = datetime(2026,12,7,tzinfo=timezone.utc)
CERT = {'issuer':'CN=Test CA','subject':'CN=example.com','not_before':'2026-11-01T00:00:00+00:00','not_after':'2027-01-01T00:00:00+00:00','protocol':'TLSv1.3','fingerprint':'a'*64}

def result(dns=None,tls=None,error=None,status='OK'):
    evidence={}
    if dns is not None: evidence['dns']=dns
    if tls is not None: evidence['tls']=tls
    if error is not None: evidence['tls_error']=error
    return {'status':status,'http':200 if status=='OK' else None,'ip':dns[0] if dns else None,'duration_ms':20,'evidence':evidence}

class TransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'db.sqlite3'; self.av=Store(self.db,'http://127.0.0.1:12345').availability
        self.av.create('A','example.com',True);self.av.create('B','other.com',True)
    def run_result(self,host,value):
        # Rewind only test fixture timestamps; production cooldown remains intact.
        self.av.last.clear()
        with connect(self.db) as c: c.execute("UPDATE availability_runs SET created_at='2026-01-01T00:00:00+00:00' WHERE host=?",(host,))
        with patch('availability.bounded_probe',return_value=value): return self.av.run(host)
    def test_dns_observation_and_pinned_address(self):
        records=[(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP,'',(ip,443)) for ip in ['8.8.8.8','1.1.1.1','8.8.8.8']]
        with patch('availability.socket.getaddrinfo',return_value=records) as resolve, patch('availability.PinnedHTTPS') as factory:
            conn=factory.return_value;conn.tls_evidence=CERT;conn.getresponse.return_value.__enter__.return_value.status=200
            r=a.probe('example.com')
            resolve.assert_called_once();factory.assert_called_once_with('example.com','1.1.1.1')
            self.assertEqual(r['evidence']['dns'],['1.1.1.1','8.8.8.8']);self.assertEqual(r['evidence']['tls'],CERT);self.assertIn('dns_ms',r['evidence']['timings']);self.assertIn('headers_ms',r['evidence']['timings']);conn.request.assert_called_once()
    def test_certificate_metadata_and_fingerprint(self):
        sock=MagicMock();der=b'fixture-certificate';sock.getpeercert.side_effect=[{'issuer':((('commonName','Test CA'),),),'subject':((('commonName','example.com'),),),'notBefore':'Nov  1 00:00:00 2026 GMT','notAfter':'Jan  1 00:00:00 2027 GMT'},der];sock.version.return_value='TLSv1.3'
        v=a.certificate_evidence(sock);self.assertEqual(v['issuer'],'commonName=Test CA');self.assertEqual(v['not_after'],CERT['not_after']);self.assertEqual(v['protocol'],'TLSv1.3');self.assertEqual(v['fingerprint'],hashlib.sha256(der).hexdigest())
        sock=MagicMock();sock.getpeercert.side_effect=[{},b''];self.assertIsNone(a.certificate_evidence(sock))
    def test_tls_metadata_survives_http_error_and_no_insecure_fallback(self):
        with patch('availability.public_ipv4',return_value='8.8.8.8'),patch('availability.PinnedHTTPS') as factory:
            conn=factory.return_value;conn.tls_evidence=CERT;conn.request.side_effect=OSError('HTTP write failure')
            self.assertEqual(a.probe('example.com')['evidence']['tls'],CERT)
            conn.tls_evidence=None;conn.request.side_effect=ssl.SSLCertVerificationError('bad cert')
            r=a.probe('example.com');self.assertEqual(r['status'],'TLS_ERROR');self.assertNotIn('tls',r['evidence']);self.assertIn('tls_error',r['evidence']);self.assertEqual(factory.call_count,2)
    def test_expiry_boundaries(self):
        for delta,risk in [(0,'EXPIRED'),(-1,'EXPIRED'),(1,'CRITICAL'),(7*86400,'CRITICAL'),(7*86400+1,'WARNING'),(30*86400,'WARNING'),(30*86400+1,'VALID')]:
            with self.subTest(delta=delta): self.assertEqual(expiry((NOW+timedelta(seconds=delta)).isoformat(),NOW)['risk'],risk)
    def test_legacy_empty_and_history_changes(self):
        with connect(self.db) as c: c.execute("INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms,source) VALUES ('example.com','2026-01-01T00:00:00+00:00','OK',200,'8.8.8.8',11,'MANUAL')")
        d=transport_history(self.av,'example.com',NOW);self.assertIsNone(d['dns']);self.assertIsNone(d['tls']);self.assertEqual(d['observations'],0);self.assertIsNotNone(d['latest_run'])
        self.run_result('example.com',result(['8.8.8.8','1.1.1.1'],CERT));self.run_result('example.com',result(['1.1.1.1','8.8.8.8'],CERT));self.run_result('other.com',result(['9.9.9.9'],{**CERT,'fingerprint':'c'*64}));last=self.run_result('example.com',result(['9.9.9.9'],{**CERT,'fingerprint':'b'*64}))
        d=transport_history(Store(self.db,'http://127.0.0.1:12345').availability,'example.com',NOW);self.assertEqual(d['observations'],3);self.assertEqual(d['change_count'],2);self.assertEqual({x['kind'] for x in d['changes']},{'DNS','TLS'});self.assertEqual(d['dns']['addresses'],['9.9.9.9']);self.assertEqual(d['tls']['run_id'],last['id']);self.assertEqual(d['tls']['risk'],'WARNING')
        failed=self.run_result('example.com',result(error={'code':10,'message':'expired'},status='TLS_ERROR'));d=transport_history(self.av,'example.com',NOW);self.assertEqual(d['latest_run']['id'],failed['id']);self.assertEqual(d['tls']['run_id'],last['id']);self.assertEqual(d['tls_error']['code'],10);self.assertEqual(d['change_count'],2)
        self.assertEqual(transport_history(self.av,'other.com',NOW)['change_count'],0)
    def test_atomic_persistence(self):
        with connect(self.db) as c: c.execute("CREATE TRIGGER reject_transport BEFORE INSERT ON availability_transport BEGIN SELECT RAISE(ABORT,'fixture'); END")
        import sqlite3
        with patch('availability.bounded_probe',return_value=result(['8.8.8.8'],CERT)),self.assertRaises(sqlite3.IntegrityError): self.av.run('example.com')
        self.assertEqual(self.av.snapshot()['runs'],[])
    def test_api_read_only_and_validation(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=Store(self.db,'http://127.0.0.1:12345'); thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start();op=build_opener(ProxyHandler({}));base=f'http://127.0.0.1:{srv.server_port}/api/availability/transport'
            try:
                with patch('availability.bounded_probe') as probe:
                    with op.open(base+'?host=example.com',timeout=5) as r: self.assertEqual(json.load(r)['observations'],0)
                    for query,code in [('?host=missing.com',404),('?host=127.0.0.1',400),('?host=example.com&host=other.com',400),('',400)]:
                        with self.assertRaises(HTTPError) as cm: op.open(base+query,timeout=5)
                        self.assertEqual(cm.exception.code,code)
                    probe.assert_not_called()
            finally:srv.shutdown();thread.join()
