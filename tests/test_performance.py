import json
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
import availability as a
from performance import performance_history, timing_values, PHASES
from server import Store, Handler, connect

class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'db.sqlite3'; self.store=Store(self.db,'http://127.0.0.1:12345')
        self.av=self.store.availability
        for h in ['example.com','other.com']:self.av.create(h,h,True)
        self.now=datetime.now(timezone.utc).replace(microsecond=0)
    def add(self,offset,ms=100,status='OK',timings=True,host='example.com'):
        with connect(self.db) as c:
            rid=c.execute('INSERT INTO availability_runs(host,created_at,status,http,duration_ms,source) VALUES (?,?,?,?,?,?)',(host,(self.now-timedelta(seconds=offset)).isoformat(),status,200 if status=='OK' else None,ms,'MANUAL')).lastrowid
            if timings is not None:
                data=dict.fromkeys(PHASES,ms/4) if timings is True else timings
                c.execute('INSERT INTO availability_transport VALUES (?,?)',(rid,json.dumps({'timings':data})))
        return rid
    def test_empty_and_legacy(self):
        self.assertIsNone(performance_history(self.av,'example.com',24,self.now)['total_latency']['median_ms'])
        self.add(5,timings=None);d=performance_history(self.av,'example.com',24,self.now)
        self.assertEqual((d['total'],d['complete_count'],d['missing_count']),(1,0,1));self.assertIsNone(d['dominant_phase'])
    def test_phases_failure_and_window(self):
        self.add(3601);self.add(20,100);self.add(10,200);self.add(1,1000,status='TIMEOUT',timings={'dns_ms':12});self.add(0,500,host='other.com')
        d=performance_history(self.av,'example.com',1,self.now)
        self.assertEqual((d['total'],d['complete_count'],d['partial_count']),(3,2,1));self.assertEqual(d['total_latency']['median_ms'],150);self.assertEqual(d['phases']['dns_ms']['p95_ms'],50);self.assertIsNone(d['dominant_phase'])
    def test_degradation_baseline_and_interrupted_sequence(self):
        for i in range(20,10,-1):self.add(i)
        for i in [3,2,1]:self.add(i,ms=300)
        d=performance_history(self.av,'example.com',24,self.now);self.assertEqual(d['diagnosis']['state'],'DEGRADED');self.assertEqual(d['diagnosis']['threshold_ms'],300)
        self.add(0,status='TIMEOUT',timings=None);self.assertEqual(performance_history(self.av,'example.com',24,self.now)['diagnosis']['state'],'INSUFFICIENT')
    def test_invalid_values(self):
        self.assertEqual(timing_values({'dns_ms':True,'tcp_ms':float('inf'),'tls_ms':-1,'headers_ms':0}),{'headers_ms':0})
    def test_real_probe_phase_contract_mocked(self):
        with patch('availability.socket.getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP,'',('8.8.8.8',443))]),patch('availability.PinnedHTTPS') as factory:
            conn=factory.return_value;conn.phase_ms={'tcp_ms':10,'tls_ms':20};conn.tls_evidence=None;conn.getresponse.return_value.__enter__.return_value.status=200
            r=a.probe('example.com');self.assertEqual(set(r['evidence']['timings']),set(PHASES));conn.connect.assert_called_once();conn.request.assert_called_once()
            conn.request.side_effect=TimeoutError();r=a.probe('example.com');self.assertEqual(r['status'],'TIMEOUT');self.assertNotIn('headers_ms',r['evidence']['timings'])
    def test_persistence_existing_evidence(self):
        with patch('availability.bounded_probe',return_value={'status':'OK','http':200,'ip':'8.8.8.8','duration_ms':100,'evidence':{'timings':dict.fromkeys(PHASES,20)}}):self.av.run('example.com')
        restored=Store(self.db,'http://127.0.0.1:12345').availability
        self.assertEqual(performance_history(restored,'example.com',24)['complete_count'],1)
    def test_api_validation(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store;t=threading.Thread(target=srv.serve_forever,daemon=True);t.start();op=build_opener(ProxyHandler({}));base=f'http://127.0.0.1:{srv.server_port}/api/availability/performance'
            try:
                with op.open(base+'?host=example.com&hours=24',timeout=5) as r:self.assertEqual(json.load(r)['host'],'example.com')
                for q,code in [('?host=example.com&hours=2',400),('?host=example.com&hours=24&hours=1',400),('?host=127.0.0.1&hours=24',400),('?host=missing.com&hours=24',404)]:
                    with self.assertRaises(HTTPError) as cm:op.open(base+q,timeout=5)
                    self.assertEqual(cm.exception.code,code)
            finally:srv.shutdown();t.join()
