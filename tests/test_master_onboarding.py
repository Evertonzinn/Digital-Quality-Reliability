"""Live onboarding and locking regressions; all HTTP targets are loopback."""
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
from auth import Auth, new_totp_secret, totp
from master.authentication import Identity
from master.server import Handler, COOKIE
from master import operations
from server import Store, connect
from tenancy import Catalog, exclusive, shared
from tenant_server import RuntimeOrganizations
from infra_backup import create as backup

ROOT=Path(__file__).resolve().parents[1]
PASSWORD='master-pass-long-123'
OTHER='tenant-pass-long-456'

def end_date(days=5):
    return (datetime.now(timezone.utc)+timedelta(days=days)).date().isoformat()

class OnboardingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'workspace';self.cat=Catalog(self.root,connect)
        self.db=self.cat.database('local');Store(self.db,'http://127.0.0.1:1')
        Auth(self.db,connect).create_user('admin',PASSWORD,'ADMIN')

    def test_live_registry_workers_and_exclusive_maintenance(self):
        with shared(self.cat.path), exclusive(self.cat.path.with_name('workspace-runtime.sqlite3')):
            registry=RuntimeOrganizations(self.cat,background=True,interval=.05)
            registry.start()
            try:
                self.assertTrue(registry.ready());local=registry.get('local')
                with self.assertRaises(BlockingIOError):backup(self.root,Path(self.tmp.name)/'backup')
                with self.assertRaises(BlockingIOError):
                    with exclusive(self.db):pass
                with self.assertRaises(BlockingIOError):
                    with exclusive(self.cat.path.with_name('workspace-runtime.sqlite3')):pass
                with self.assertRaises(ValueError):operations.create_org(self.root,'invalid','Bad','admin',OTHER,'START_V1','TRIAL',end_date(30))
                self.assertFalse((self.root/'organizations'/'invalid').exists())
                operations.create_org(self.root,'agency','Agency','admin',OTHER,'START_V1','ACTIVE',end_date())
                deadline=time.monotonic()+8
                while registry.get('agency') is None and time.monotonic()<deadline:time.sleep(.05)
                org=registry.get('agency');self.assertIsNotNone(org);self.assertIs(registry.get('local'),local)
                self.assertIs(org.store.browser.lock,local.store.browser.lock)
                self.assertEqual(len(registry.workers),4);self.assertTrue(registry.ready())
                time.sleep(.15);self.assertEqual(len(registry.workers),4)
                with connect(org.store.path) as c:self.assertEqual(c.execute('SELECT state FROM billing_contract').fetchone()[0],'ACTIVE')
                with self.assertRaises(ValueError):operations.create_org(self.root,'agency','Duplicate','admin',OTHER,'START_V1','ACTIVE',end_date())
                operations.change_contract(self.root,'agency','START_V1','PAST_DUE',end_date(),2)
                with self.assertRaises(ValueError):org.store.availability.create('blocked','example.com',True)
                with self.assertRaises(ValueError):operations.change_contract(self.root,'agency','START_V1','ACTIVE',end_date(),2)
                operations.change_contract(self.root,'agency','START_V1','ACTIVE',end_date(),3)
                self.assertEqual(org.store.availability.create('allowed','example.com',True),'example.com')
            finally:registry.stop()
            self.assertTrue(all(not w.thread.is_alive() for w in registry.workers))

    def test_real_http_master_to_running_workspace(self):
        identity=Identity(Path(self.tmp.name)/'master');secret=new_totp_secret();now=int(time.time());step=now//30
        identity.create('owner',PASSWORD,secret,step-2)
        master=ThreadingHTTPServer(('127.0.0.1',0),Handler);master.identity=identity;master.data_dir=self.root
        thread=threading.Thread(target=master.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join);self.addCleanup(master.server_close);self.addCleanup(master.shutdown)
        env={k:v for k,v in os.environ.items() if not k.startswith('DQR_')}
        with subprocess.Popen([sys.executable,'-B',str(ROOT/'tenant_server.py'),'--data-dir',str(self.root),'--port','0','--no-background-workers'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env) as proc:
            try:
                self.assertTrue(select.select([proc.stdout],[],[],10)[0]);msg=json.loads(proc.stdout.readline());self.assertFalse(msg['background_workers'])
                ws=f'http://127.0.0.1:{msg["port"]}';ms=f'http://localhost:{master.server_port}';op=build_opener(ProxyHandler({}))
                def call(base,path,data=None,cookie=None,csrf=None):
                    headers={}
                    if data is not None:headers.update({'Content-Type':'application/json','Origin':base})
                    if cookie:headers['Cookie']=cookie
                    if csrf:headers['X-DQR-Master-CSRF' if base==ms else 'X-DQR-CSRF']=csrf
                    try:r=op.open(Request(base+path,data=None if data is None else json.dumps(data).encode(),headers=headers),timeout=5)
                    except HTTPError as e:r=e
                    with r:return r.code,json.loads(r.read()),r.headers
                self.assertEqual(call(ws,'/api/ready')[0],200)
                with patch('master.authentication.time.time',return_value=now):
                    status,_,headers=call(ms,'/api/login',dict(username='owner',password=PASSWORD,code=totp(secret,step)));self.assertEqual(status,200)
                    master_cookie=headers['Set-Cookie'].split(';')[0];csrf=call(ms,'/api/session',cookie=master_cookie)[1]['csrf']
                    data=dict(slug='agency',name='Agency',username='admin',password=OTHER,plan='START_V1',state='ACTIVE',ends=end_date(),code=totp(secret,step+1),confirmed=True)
                    self.assertEqual(call(ms,'/api/organizations',data,master_cookie,csrf)[0],200)
                # No new process, no reload command, no probe to an external target.
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    status,_,headers=call(ws,'/api/auth/login',dict(organization='agency',username='admin',password=OTHER))
                    if status==200:break
                    time.sleep(.25)
                self.assertEqual(status,200);self.assertIsNone(proc.poll())
                tenant_cookie=headers['Set-Cookie'].split(';')[0];tenant_csrf=call(ws,'/api/auth/session',cookie=tenant_cookie)[1]['csrf']
                self.assertEqual(call(ws,'/api/billing',cookie=tenant_cookie)[1]['contract']['effective_state'],'ACTIVE')
                self.assertEqual(call(ms,'/api/dashboard',cookie=tenant_cookie)[0],401)
                self.assertEqual(call(ws,'/api/state',cookie=master_cookie)[0],401)
                with patch('master.authentication.time.time',return_value=now+60):
                    contract=dict(slug='agency',plan='START_V1',state='PAST_DUE',ends=end_date(),revision=2,code=totp(secret,step+2),confirmed=True)
                    self.assertEqual(call(ms,'/api/contracts',contract,master_cookie,csrf)[0],200)
                self.assertEqual(call(ws,'/api/billing',cookie=tenant_cookie)[1]['contract']['effective_state'],'PAST_DUE')
                self.assertEqual(call(ws,'/api/state',cookie=tenant_cookie)[0],200)
                self.assertEqual(call(ws,'/api/ready')[0],200)
                proc.send_signal(signal.SIGTERM);out,err=proc.communicate(timeout=12);self.assertEqual(proc.returncode,0,err);self.assertIn('dqr_stopped',out)
            finally:
                if proc.poll() is None:proc.kill();proc.communicate()

if __name__=='__main__':unittest.main()
