import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from server import Auth, Store, connect, AuthenticatedHandler
from tenancy import Catalog
from tenant_server import contexts
from reports import report_data,pdf_report
import portal,portfolio

PASSWORD='customer-password-123'
HOST='example.com'

class PortalTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'db.sqlite3'
        self.auth=Auth(self.db,connect)
        self.store=Store(self.db,'http://127.0.0.1:12345'); self.av=self.store.availability
        self.a=portfolio.create(self.av,'Cliente A');self.b=portfolio.create(self.av,'Cliente B')
        self.av.create('Monitor A',HOST,True);self.av.create('Monitor B','example.org',True)
        self.now=datetime.now(timezone.utc).replace(microsecond=0)
        self.old=self.row(HOST,self.now-timedelta(minutes=20),777)
        portfolio.assign(self.av,HOST,self.a);portfolio.assign(self.av,'example.org',self.b)
        # Deterministic grant instant; production boundary is written by the trigger.
        with connect(self.db) as c:c.execute('UPDATE portal_boundaries SET since=?',((self.now-timedelta(minutes=10)).isoformat(),))
        self.new=self.row(HOST,self.now-timedelta(minutes=5),123)
        self.other=self.row('example.org',self.now-timedelta(minutes=5),456)
        self.auth.create_user('admin',PASSWORD,'ADMIN')
        self.auth.create_user('clienta',PASSWORD,'VIEWER',client_id=self.a)
        self.auth.create_user('clientb',PASSWORD,'VIEWER',client_id=self.b)
        self.auth.create_user('internal',PASSWORD,'VIEWER')

    def row(self,host,stamp,duration):
        with connect(self.db) as c:
            return c.execute("INSERT INTO availability_runs(host,created_at,status,http,duration_ms) VALUES (?,?,'OK',200,?)",(host,stamp.isoformat(),duration)).lastrowid

    def test_scoped_summary_report_and_old_evidence(self):
        with connect(self.db) as c:
            c.execute("INSERT INTO https_incidents(host,kind,severity,state,first_run,confirmed_run,last_run) VALUES (?,'LATENCY','MEDIUM','OPEN',?,?,?)",(HOST,self.old,self.new,self.new))
        d=portal.dashboard(self.av,'clienta',self.now); self.assertEqual(len(d['monitors']),1)
        m=d['monitors'][0];self.assertEqual(m['host'],HOST);self.assertEqual(m['summary']['mean_ms'],123);self.assertEqual(m['incidents'],[])
        r=report_data(self.av,HOST,24,self.now,customer_username='clienta');self.assertEqual(r['summary']['total'],1);self.assertEqual(r['incident_count'],0);self.assertEqual(r['recent'][0]['id'],self.new)
        self.assertEqual(report_data(self.av,HOST,24,self.now)['summary']['total'],2)
        self.assertTrue(pdf_report(r).startswith(b'%PDF-'))
        with self.assertRaises(KeyError): report_data(self.av,'example.org',24,self.now,customer_username='clienta')
        with self.assertRaises(PermissionError):portal.dashboard(self.av,'internal',self.now)

    def test_reassignment_and_noop(self):
        before=portal.dashboard(self.av,'clienta',self.now)['monitors'][0]['since']
        portfolio.assign(self.av,HOST,self.a)
        self.assertEqual(portal.dashboard(self.av,'clienta',self.now)['monitors'][0]['since'],before)
        portfolio.assign(self.av,HOST,self.b)
        self.assertEqual(portal.dashboard(self.av,'clienta',self.now)['monitors'],[])
        m=next(m for m in portal.dashboard(self.av,'clientb',self.now)['monitors'] if m['host']==HOST)
        self.assertEqual(m['summary']['total'],0)
        self.assertEqual(report_data(self.av,HOST,24,self.now,customer_username='clientb')['summary']['total'],0)
        portfolio.assign(self.av,HOST,None);portfolio.assign(self.av,HOST,self.a)
        self.assertEqual(portal.dashboard(self.av,'clienta',self.now)['monitors'][0]['summary']['total'],0)

    def test_atomic_account_and_revocation(self):
        with self.assertRaises(ValueError):self.auth.create_user('invalid',PASSWORD,'VIEWER',client_id=999)
        with self.assertRaises(ValueError):self.auth.create_user('elevated',PASSWORD,'ADMIN',client_id=self.a)
        with connect(self.db) as c:self.assertFalse(c.execute("SELECT 1 FROM auth_users WHERE username IN ('invalid','elevated')").fetchone())
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.db) as c:c.execute("DELETE FROM portal_accounts WHERE username='clienta'")
        _,token=self.auth.login('clienta',PASSWORD,'');self.assertEqual(self.auth.session(token)['client_id'],self.a)
        portal.revoke(self.av,'clienta','admin');self.assertIsNone(self.auth.session(token));self.assertEqual(self.auth.login('clienta',PASSWORD,'')[0],401)
        with self.assertRaises(PermissionError):portal.dashboard(self.av,'clienta',self.now)
        with self.assertRaises(KeyError):portal.revoke(self.av,'admin','admin')

    def test_brand_validation_and_separation(self):
        for color in ('#ffffff','red','url(https://evil.invalid)','<script>'):
            with self.assertRaises(ValueError):portal.save_brand(self.av,'Brand',color)
        portal.save_brand(self.av,'Agência & Cia','#17365d')
        d=report_data(self.av,HOST,24,self.now);self.assertEqual(d['branding']['name'],'Agência & Cia');self.assertTrue(pdf_report(d).startswith(b'%PDF'))
        Auth(Path(self.tmp.name)/'other.db',connect);other=Store(Path(self.tmp.name)/'other.db','http://127.0.0.1:12345');self.assertEqual(portal.administration(self.av)['brand']['name'],'Agência & Cia')
        with connect(other.path) as c:self.assertEqual(portal.brand(c),portal.DEFAULT_BRAND)

    def test_http_deny_by_default_and_admin_actions(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),AuthenticatedHandler);server.store=self.store;server.auth=self.auth
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start();self.addCleanup(server.server_close);self.addCleanup(t.join);self.addCleanup(server.shutdown)
        base=f'http://127.0.0.1:{server.server_port}';op=build_opener(ProxyHandler({}))
        def call(path,data=None,cookie=None,csrf=None):
            h={}
            if data is not None:h.update({'Content-Type':'application/json','Origin':base})
            if cookie:h['Cookie']=cookie
            if csrf:h['X-DQR-CSRF']=csrf
            req=Request(base+path,data=None if data is None else json.dumps(data).encode(),headers=h)
            try:r=op.open(req,timeout=8)
            except HTTPError as e:r=e
            with r:return r.code,r.read(),r.headers
        def login(user):
            code,_,h=call('/api/auth/login',{'username':user,'password':PASSWORD});self.assertEqual(code,200)
            cookie=h['Set-Cookie'].split(';')[0];s=json.loads(call('/api/auth/session',cookie=cookie)[1]);return cookie,s['csrf']
        a,acsrf=login('admin');c,ccsrf=login('clienta');v,_=login('internal')
        self.assertIn(b'/portal.js',call('/',cookie=c)[1]);self.assertIn(b'/portal-admin',call('/',cookie=a)[1]);self.assertEqual(call('/api/portal/admin',cookie=v)[0],403)
        for path in ['/api/state','/api/availability','/api/browser','/api/browser/1/screenshot','/api/availability/history?host=example.org&hours=24','/api/reports/https.pdf?host=example.com&hours=24','/api/auth/audit','/api/maintenance','/api/billing','/billing','/billing.js','/portal-admin','/app.js']:
            self.assertEqual(call(path,cookie=c)[0],403,path)
        self.assertEqual(call('/api/portal/dashboard?client_id=2',cookie=c)[0],403)
        code,body,_=call('/api/portal/dashboard',cookie=c);self.assertEqual(code,200);self.assertIn(b'example.com',body);self.assertNotIn(b'example.org',body)
        self.assertEqual(call('/api/portal/report.pdf?host=example.org&hours=24',cookie=c)[0],404)
        self.assertEqual(call('/api/portal/report.pdf?host=example.com&hours=24',cookie=c)[0],200)
        self.assertEqual(call('/api/portal/admin/brand',{'name':'X','color':'#17365D'},c,ccsrf)[0],403)
        self.assertEqual(call('/api/portal/admin/brand',{'name':'X','color':'#17365D'},a)[0],403)
        self.assertEqual(call('/api/portal/admin/accounts',{'username':'newclient','password':PASSWORD,'client_id':self.b},a,acsrf)[0],201)
        self.assertEqual(call('/api/portal/admin/revoke',{'username':'clienta'},a,acsrf)[0],200)
        self.assertEqual(call('/api/portal/dashboard',cookie=c)[0],401)

if __name__=='__main__':unittest.main()
