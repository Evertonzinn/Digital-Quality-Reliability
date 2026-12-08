import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from server import Store, Handler, connect
from history import history, summarize


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name)/'db.sqlite3'
        self.store = Store(self.db,'http://127.0.0.1:12345')
        self.av = self.store.availability
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.av.create('A','example.com',True)
        self.av.create('B','other.com',True)

    def add(self, seconds, status='OK', ms=10, host='example.com'):
        at = (self.now-timedelta(seconds=seconds)).isoformat(timespec='seconds')
        with connect(self.db) as c:
            c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms,source) VALUES (?,?,?,?,?,?,?)',
                      (host,at,status,200 if status=='OK' else None,None,ms,'SCHEDULED'))

    def test_empty_is_not_100_percent(self):
        d=history(self.av,'example.com',24,self.now)
        self.assertIsNone(d['summary']['success_pct']);self.assertIsNone(d['summary']['p95_ms'])
        self.assertEqual(d['empty_buckets'],48); self.assertEqual(d['recent'],[])

    def test_unknown_and_failures_are_distinct(self):
        for status in ['OK','OK','HTTP_ERROR','TLS_ERROR','NETWORK_ERROR','TIMEOUT','REDIRECT','BLOCKED','INCONCLUSIVE']:
            self.add(10,status)
        s=history(self.av,'example.com',1,self.now)['summary']
        self.assertEqual((s['total'],s['ok'],s['failed'],s['unknown']),(9,2,4,3))
        self.assertEqual(s['success_pct'],33.33)
        self.assertIsNone(summarize([{'status':'REDIRECT','duration_ms':20}])['success_pct'])

    def test_percentile_and_latency_only_success(self):
        for i in range(1,21):self.add(15,'OK',i)
        self.add(15,'TIMEOUT',10000)
        s=history(self.av,'example.com',1,self.now)['summary']
        self.assertEqual((s['min_ms'],s['mean_ms'],s['p95_ms'],s['max_ms']),(1,10.5,19,20))

    def test_window_boundary_isolation_and_buckets(self):
        for offset in [3601,3600,3300,1,0,-1]:self.add(offset)
        self.add(1,host='other.com')
        d=history(self.av,'example.com',1,self.now)
        self.assertEqual(d['summary']['total'],4)
        self.assertEqual([b['total'] for b in d['buckets']],[1,1]+[0]*9+[2])
        self.assertEqual(d['empty_buckets'],9)
        self.assertEqual(sum(b['total'] for b in d['buckets']),d['summary']['total'])

    def test_summary_includes_beyond_last_100(self):
        for i in range(150):self.add(i)
        self.av.set_state('example.com','ARCHIVED')
        d=history(self.av,'example.com',24,self.now)
        self.assertEqual(d['summary']['total'],150);self.assertEqual(len(d['recent']),100)
        self.assertEqual(d['recent'][0]['source'],'SCHEDULED')

    def test_validation_and_api(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store; thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{srv.server_port}/api/availability/history';op=build_opener(ProxyHandler({}))
            try:
                self.add(5)
                with op.open(base+'?host=example.com&hours=24',timeout=5) as r:self.assertEqual(json.load(r)['summary']['total'],1)
                for q,code in [('?host=example.com&hours=2',400),('?host=example.com&hours=24&hours=1',400),('?host=127.0.0.1&hours=24',400),('?host=missing.com&hours=24',404),('',400)]:
                    with self.assertRaises(HTTPError) as cm:op.open(base+q,timeout=5)
                    self.assertEqual(cm.exception.code,code)
                with self.assertRaises(HTTPError) as cm:op.open(Request(base+'?host=example.com&hours=24',headers={'Host':'evil.com'}),timeout=5)
                self.assertEqual(cm.exception.code,403)
            finally:srv.shutdown();thread.join()
