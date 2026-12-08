import json
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from unittest.mock import patch
from server import Auth, connect, AuthenticatedHandler
from tenancy import Catalog, exclusive
from tenant_server import contexts

PASSWORD='local-long-password-123'
OTHER='different-password-456'

class TenancyTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.catalog=Catalog(Path(self.tmp.name),connect)
        Auth(self.catalog.database('local'),connect).create_user('admin',PASSWORD,'ADMIN')
    def add(self,key,password=OTHER):
        self.catalog.create(key,key.title(),lambda db:Auth(db,connect).create_user('admin',password,'ADMIN'))
    def test_catalog_limits_and_no_adoption(self):
        for name in ('../x','a/b','LOCAL','a','x'*33):
            with self.assertRaises(ValueError):self.add(name)
        self.add('alpha');self.add('bravo')
        self.assertEqual(len(self.catalog.list()),3)
        with self.assertRaises(ValueError):self.add('charlie')
        with self.assertRaises(ValueError):self.add('alpha')
    def test_symlink_and_hardlink_rejected(self):
        db=self.catalog.database('alpha');db.symlink_to(self.catalog.database('local'))
        with self.assertRaises(ValueError):self.catalog.database('alpha')
        db.unlink();os.link(self.catalog.database('local'),db)
        with self.assertRaises(ValueError):self.catalog.database('alpha')
    def test_legacy_global_secrets_blocked(self):
        with patch.dict(os.environ,{'DQR_TELEGRAM_TOKEN':'example'}), ExitStack() as stack:
            with self.assertRaises(ValueError):contexts(self.catalog,stack)
    def test_missing_db_and_exclusive_lock(self):
        self.add('alpha');self.catalog.database('alpha').unlink()
        with ExitStack() as stack:
            with self.assertRaises(ValueError):contexts(self.catalog,stack)
        db=self.catalog.database('local')
        with exclusive(db):
            with self.assertRaises(BlockingIOError):
                with exclusive(db):pass
    def test_http_same_listener_cross_tenant(self):
        self.add('alpha')
        with ExitStack() as stack:
            orgs=contexts(self.catalog,stack)
            self.assertIs(orgs['local'].store.browser.lock,orgs['alpha'].store.browser.lock)
            a,b=orgs['local'].store,orgs['alpha'].store
            a.availability.create('A secret monitor','https://example.com',True)
            b.availability.create('B secret monitor','https://example.org',True)
            with connect(a.path) as c:
                c.execute("INSERT INTO browser_runs(host,created_at,status,evidence,screenshot) VALUES ('example.com','2026-01-01T00:00:00+00:00','RENDERED','{}',?)",(b'private-A',))
            with connect(b.path) as c:
                c.execute("INSERT INTO browser_runs(host,created_at,status,evidence,screenshot) VALUES ('example.org','2026-01-01T00:00:00+00:00','RENDERED','{}',?)",(b'private-B',))
            server=ThreadingHTTPServer(('127.0.0.1',0),AuthenticatedHandler);server.organizations=orgs
            stack.callback(server.server_close);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();stack.callback(thread.join);stack.callback(server.shutdown)
            base=f'http://127.0.0.1:{server.server_port}';op=build_opener(ProxyHandler({}))
            def call(path,data=None,cookie=None,csrf=None,expected=None):
                headers={}
                if data is not None:headers.update({'Content-Type':'application/json','Origin':base})
                if cookie:headers['Cookie']=cookie
                if csrf:headers['X-DQR-CSRF']=csrf
                if expected:headers['X-DQR-Organization']=expected
                req=Request(base+path,data=None if data is None else json.dumps(data).encode(),headers=headers)
                try:r=op.open(req,timeout=5)
                except HTTPError as e:r=e
                with r:return r.code,r.read(),r.headers
            def login(key,password):
                code,_,h=call('/api/auth/login',{'organization':key,'username':'admin','password':password});self.assertEqual(code,200)
                cookie=h['Set-Cookie'].split(';')[0];info=json.loads(call('/api/auth/session',cookie=cookie)[1]);self.assertEqual(info['organization'],key);return cookie,info['csrf']
            self.assertEqual(call('/api/auth/login',{'organization':'alpha','username':'admin','password':PASSWORD})[0],401)
            self.assertEqual(call('/api/auth/login',{'organization':{},'username':'admin','password':PASSWORD})[0],401)
            ca,xa=login('local',PASSWORD);cb,xb=login('alpha',OTHER)
            self.assertEqual(call('/api/availability',cookie=ca.replace('=local.','=alpha.'))[0],401)
            self.assertIn(b'A secret monitor',call('/api/availability',cookie=ca)[1]);self.assertNotIn(b'B secret monitor',call('/api/availability',cookie=ca)[1])
            self.assertIn(b'B secret monitor',call('/api/availability',cookie=cb)[1]);self.assertNotIn(b'A secret monitor',call('/api/availability',cookie=cb)[1])
            self.assertEqual(call('/api/availability',cookie=cb,expected='local')[0],409)
            self.assertEqual(call('/api/maintenance',cookie=cb,expected='local')[0],409)
            import billing,time
            with connect(a.path) as conn:
                conn.execute('BEGIN IMMEDIATE');billing.change(conn,'START_V1','ACTIVE',int(time.time())+86400)
            self.assertEqual(json.loads(call('/api/billing',cookie=ca)[1])['contract']['plan'],'START_V1')
            self.assertEqual(json.loads(call('/api/billing',cookie=cb)[1])['contract']['plan'],'LOCAL')
            self.assertEqual(call('/api/billing?org=local',cookie=cb)[0],400)
            self.assertEqual(call('/api/billing',cookie=cb,expected='local')[0],409)
            self.assertEqual(call('/api/maintenance?org=local',cookie=cb)[0],400)
            self.assertEqual(call('/api/maintenance')[0],401)
            import maintenance
            maintenance.set_policy(a.path,180)
            self.assertEqual(json.loads(call('/api/maintenance',cookie=ca)[1])['days'],180)
            self.assertEqual(json.loads(call('/api/maintenance',cookie=cb)[1])['days'],90)
            self.assertEqual(call('/api/availability/history?host=example.com&hours=24',cookie=cb)[0],404)
            self.assertEqual(call('/api/reports/https.pdf?host=example.com&hours=24',cookie=cb)[0],404)
            self.assertEqual(call('/api/browser/1/screenshot?organization=local',cookie=cb)[0],409)
            self.assertEqual(call('/api/browser/1/screenshot?organization=alpha',cookie=cb)[1],b'private-B')
            self.assertEqual(call('/api/browser/1/screenshot?organization=local',cookie=ca)[1],b'private-A')
            self.assertEqual(call('/api/availability/monitors/rename',{'host':'example.com','name':'changed'},cb,xb)[0],404)
            self.assertEqual(call('/api/availability/monitors/rename',{'host':'example.org','name':'changed'},cb,xa)[0],403)
            self.assertEqual(call('/api/auth/logout',{},ca,xa)[0],200)
            self.assertEqual(call('/api/state',cookie=ca)[0],401);self.assertEqual(call('/api/state',cookie=cb)[0],200)

if __name__=='__main__':unittest.main()
