import json
import tempfile
import threading
import time
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from urllib.request import build_opener,ProxyHandler,Request
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from auth import new_totp_secret,totp
from server import Auth,Store,connect
from tenancy import Catalog,exclusive
from master.authentication import Identity
from master import operations
from master.server import Handler,COOKIE

PASSWORD='a-long-master-password-42'

class MasterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'workspace';self.catalog=Catalog(self.root,connect)
        self.db=self.catalog.database('local');self.store=Store(self.db,'http://127.0.0.1:1');Auth(self.db,connect).create_user('admin',PASSWORD,'ADMIN')
        self.identity=Identity(Path(self.tmp.name)/'master');self.secret=new_totp_secret();self.now=int(time.time());self.step=self.now//30
        self.identity.create('owner',PASSWORD,self.secret,self.step-2)
    def test_mandatory_mfa_and_replay(self):
        self.assertEqual(self.identity.login('owner',PASSWORD,None,self.now)[0],401)
        self.assertEqual(self.identity.login('admin',PASSWORD,totp(self.secret,self.step),self.now)[0],401)
        status,token=self.identity.login('owner',PASSWORD,totp(self.secret,self.step),self.now);self.assertEqual(status,200)
        session=self.identity.session(token,self.now);self.assertEqual(session['role'],'MASTER')
        self.assertEqual(self.identity.login('owner',PASSWORD,totp(self.secret,self.step),self.now)[0],401)
        self.assertFalse(self.identity.step_up(session,totp(self.secret,self.step),self.now));self.assertTrue(self.identity.step_up(session,totp(self.secret,self.step+1),self.now+30))
        self.assertIsNone(self.identity.session(token,self.now+901));self.identity.logout(token);self.assertIsNone(self.identity.session(token,self.now))
        self.assertEqual(self.identity.db.stat().st_mode&0o777,0o600)
        self.assertEqual(Path(str(self.identity.db)+'.key').stat().st_mode&0o777,0o600)
    def test_catalog_and_billing_rules(self):
        operations.create_org(self.root,'agency','Agência','admin',PASSWORD)
        self.store.availability.create('Private monitor','example.com',True)
        end=(datetime.now(timezone.utc)+timedelta(days=3)).date().isoformat()
        with exclusive(self.catalog.path):
            self.assertEqual(operations.dashboard(self.root)['totals']['active_monitors'],1)
            with self.assertRaises(BlockingIOError):operations.create_org(self.root,'other','Other','admin',PASSWORD)
            with self.assertRaises(BlockingIOError):operations.change_contract(self.root,'agency','START_V1','ACTIVE',end,1)
        self.assertEqual(operations.change_contract(self.root,'agency','START_V1','ACTIVE',end,1),2)
        with self.assertRaises(ValueError):operations.change_contract(self.root,'agency','AGENCY_V1','ACTIVE',end,1)
        d=operations.dashboard(self.root);self.assertTrue(d['complete']);self.assertEqual(d['totals']['mrr_cents'],29900);self.assertEqual(d['arr_cents'],358800)
        self.assertNotIn('Private monitor',json.dumps(d));self.assertNotIn('example.com',json.dumps(d))
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT plan FROM billing_contract').fetchone()[0],'LOCAL')
        self.catalog.database('agency').unlink();d=operations.dashboard(self.root);self.assertFalse(d['complete']);self.assertEqual(d['readable'],1)
    def test_http_security(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.identity=self.identity;server.data_dir=self.root
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();self.addCleanup(thread.join);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        base=f'http://localhost:{server.server_port}';op=build_opener(ProxyHandler({}))
        def call(path,data=None,cookie=None,csrf=None,origin=base,host=None):
            h={}
            if data is not None:h.update({'Content-Type':'application/json','Origin':origin})
            if cookie:h['Cookie']=cookie
            if csrf:h['X-DQR-Master-CSRF']=csrf
            if host:h['Host']=host
            req=Request(base+path,data=None if data is None else json.dumps(data).encode(),headers=h)
            try:r=op.open(req,timeout=5)
            except HTTPError as e:r=e
            with r:return r.code,r.read(),r.headers
        self.assertEqual(call('/api/dashboard')[0],401)
        self.assertEqual(call('/api/health',host='evil.test')[0],403)
        self.assertEqual(call('/api/login',{'username':'owner','password':PASSWORD,'code':totp(self.secret,self.step)},origin='http://evil.test')[0],403)
        tenant=Auth(self.db,connect);_,t=tenant.login('admin',PASSWORD,None)
        self.assertEqual(call('/api/dashboard',cookie=COOKIE+'='+t)[0],401)
        with patch('master.authentication.time.time',return_value=self.now):
            status,_,h=call('/api/login',{'username':'owner','password':PASSWORD,'code':totp(self.secret,self.step)});self.assertEqual(status,200)
            cookie=h['Set-Cookie'].split(';')[0];self.assertIn('HttpOnly',h['Set-Cookie']);csrf=json.loads(call('/api/session',cookie=cookie)[1])['csrf']
            self.assertEqual(call('/api/dashboard',cookie=cookie)[0],200);self.assertEqual(call('/api/availability',cookie=cookie)[0],404)
            data={'slug':'agency','name':'Agency','username':'admin','password':PASSWORD,'confirmed':True,'plan':'START_V1','state':'ACTIVE','ends':(datetime.now(timezone.utc)+timedelta(days=3)).date().isoformat(),'code':totp(self.secret,self.step+1)}
            self.assertEqual(call('/api/organizations',data,cookie)[0],403)
            self.assertEqual(call('/api/organizations',{**data,'confirmed':False},cookie,csrf)[0],400)
            with exclusive(self.catalog.path):self.assertEqual(call('/api/organizations',data,cookie,csrf)[0],409)
        with patch('master.authentication.time.time',return_value=self.now+60):
            data['code']=totp(self.secret,self.step+2);self.assertEqual(call('/api/organizations',data,cookie,csrf)[0],200)
            self.assertEqual(call('/api/audit',cookie=cookie)[0],200);self.assertNotIn(PASSWORD.encode(),call('/api/audit',cookie=cookie)[1]);self.assertEqual(call('/api/logout',{},cookie,csrf)[0],200);self.assertEqual(call('/api/dashboard',cookie=cookie)[0],401)

if __name__=='__main__':unittest.main()
