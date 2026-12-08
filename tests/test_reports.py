import json, tempfile, threading, unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta
from urllib.request import build_opener, ProxyHandler
from urllib.error import HTTPError
from unittest.mock import patch
from server import Store, connect, Handler, ThreadingHTTPServer
from reports import report_data, pdf_report
from performance import PHASES

class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'test.sqlite3'; self.store=Store(self.db,'http://127.0.0.1:12345'); self.av=self.store.availability
        self.av.create('Cliente <A>','example.com',True); self.av.create('Outro cliente','example.net',True)
        self.now=datetime.now(timezone.utc).replace(microsecond=0)
    def row(self,host='example.com',offset=-60,status='OK',evidence=None):
        with connect(self.db) as c:
            rid=c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms,source) VALUES (?,?,?,?,?,?,?)',(host,(self.now+timedelta(seconds=offset)).isoformat(),status,200 if status=='OK' else None,'8.8.8.8',100,'MANUAL')).lastrowid
            if evidence is not None: c.execute('INSERT INTO availability_transport VALUES (?,?)',(rid,json.dumps(evidence)))
        return rid
    def test_empty(self):
        d=report_data(self.av,'example.com',24,self.now); self.assertIsNone(d['summary']['success_pct']);self.assertEqual(d['complete_count'],0);self.assertIsNone(d['tls']);self.assertEqual(d['incident_count'],0);self.assertTrue(all(not b['total'] for b in d['buckets']))
    def test_scope_and_counts(self):
        self.row(offset=-3601);self.row(offset=1);self.row('example.net');self.row(evidence={'timings':dict.fromkeys(PHASES,20),'secret':'must-not-leak'});self.row(status='TIMEOUT');self.row(status='REDIRECT')
        d=report_data(self.av,'example.com',1,self.now);self.assertEqual(d['summary']['total'],3);self.assertEqual(d['summary']['success_pct'],50);self.assertEqual(d['complete_count'],1);self.assertNotIn('must-not-leak',json.dumps(d));self.assertNotIn('example.net',json.dumps(d))
        with self.assertRaises(KeyError):report_data(self.av,'missing.com',1,self.now)
        with self.assertRaises(ValueError):report_data(self.av,'example.com',2,self.now)
    def test_tls_and_incidents(self):
        cert={'issuer':'CA <test>','protocol':'TLSv1.3','not_after':(self.now+timedelta(days=5)).isoformat()}; first=self.row(offset=-100,status='TIMEOUT'); confirmed=self.row(offset=-90,status='TIMEOUT');self.row(offset=-80,evidence={'tls':cert});self.row(offset=-60,status='TLS_ERROR')
        with connect(self.db) as c:c.execute("INSERT INTO https_incidents(host,kind,severity,state,first_run,confirmed_run,last_run) VALUES ('example.com','HTTPS_FAILURE','HIGH','OPEN',?,?,?)",(first,confirmed,confirmed))
        d=report_data(self.av,'example.com',1,self.now);self.assertTrue(d['tls_failure_after']);self.assertEqual(d['tls']['risk'],'CRITICAL');self.assertEqual(d['incident_count'],1);self.assertIsNone(d['incidents'][0]['resolved_at'])
    def test_pdf(self):
        self.row();d=report_data(self.av,'example.com',24,self.now);out=pdf_report(d);self.assertTrue(out.startswith(b'%PDF-'));self.assertTrue(out.rstrip().endswith(b'%%EOF'))
    def test_api(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store;t=threading.Thread(target=srv.serve_forever,daemon=True);t.start();op=build_opener(ProxyHandler({}));base=f'http://127.0.0.1:{srv.server_port}/api/reports/https.pdf'
            try:
                with op.open(base+'?host=example.com&hours=24',timeout=5) as r:self.assertEqual(r.headers.get_content_type(),'application/pdf');self.assertIn('attachment',r.headers['Content-Disposition']);self.assertTrue(r.read().startswith(b'%PDF-'))
                for q,code in [('?host=example.com&hours=2',400),('?host=example.com&hours=24&hours=1',400),('?host=127.0.0.1&hours=24',400),('?host=missing.com&hours=24',404)]:
                    with self.assertRaises(HTTPError) as cm:op.open(base+q,timeout=5)
                    self.assertEqual(cm.exception.code,code)
                with patch('server.pdf_report',side_effect=ImportError):
                    with self.assertRaises(HTTPError) as cm:op.open(base+'?host=example.com&hours=24',timeout=5)
                    self.assertEqual(cm.exception.code,503)
            finally:srv.shutdown();t.join()
