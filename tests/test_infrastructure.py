import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from server import Auth,Store,connect
from tenancy import Catalog,exclusive
from infra_backup import create,verify,restore

ROOT=Path(__file__).resolve().parents[1]

class InfrastructureTests(unittest.TestCase):
    def test_full_backup_and_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'data'; cat=Catalog(root,connect)
            def provision(db):
                Auth(db,connect).create_user('admin','long-password-123','ADMIN','JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP')
                Store(db,'http://127.0.0.1:1')
            provision(cat.database('local'));cat.create('alpha','Alpha',provision)
            target=Path(tmp)/'backup'
            with exclusive(cat.path):
                with self.assertRaises(BlockingIOError): create(root,target)
            self.assertFalse(target.exists())
            with connect(cat.database('local')) as c:
                c.execute("INSERT INTO auth_sessions VALUES ('digest','admin','csrf',1,1)")
            self.assertEqual(create(root,target)['databases'],2)
            self.assertEqual(verify(target)['status'],'VERIFIED')
            restored=Path(tmp)/'restored'
            self.assertFalse(restore(target,restored)['promoted'])
            with connect(restored/'dqr.sqlite3') as c:self.assertEqual(c.execute('SELECT count(*) FROM auth_sessions').fetchone()[0],0)
            with connect(root/'dqr.sqlite3') as c:self.assertEqual(c.execute('SELECT count(*) FROM auth_sessions').fetchone()[0],1)
            with self.assertRaises(FileExistsError):restore(target,restored)
            with self.assertRaises(FileExistsError):create(root,target)
            with (target/'dqr.sqlite3.key').open('ab') as f:f.write(b'x')
            with self.assertRaises(ValueError):verify(target)
    def test_real_process_readiness_and_sigterm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cat=Catalog(root,connect);db=cat.database('local')
            Auth(db,connect).create_user('admin','long-password-123','ADMIN')
            env={k:v for k,v in os.environ.items() if not k.startswith('DQR_')}
            with subprocess.Popen([sys.executable,'-B',str(ROOT/'tenant_server.py'),'--data-dir',tmp,'--port','0','--no-background-workers'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env) as proc:
                try:
                    import select
                    self.assertTrue(select.select([proc.stdout],[],[],10)[0])
                    msg=json.loads(proc.stdout.readline());self.assertFalse(msg['background_workers']); self.assertEqual(msg['mode'],'local')
                    base=f'http://127.0.0.1:{msg["port"]}'; op=build_opener(ProxyHandler({}))
                    def call(path,host=None):
                        try: r=op.open(Request(base+path,headers={'Host':host} if host else {}),timeout=3)
                        except HTTPError as e:r=e
                        with r:return r.code,json.load(r)
                    self.assertEqual(call('/api/ready'),(200,{'status':'READY'}))
                    self.assertEqual(call('/api/ready','external.example')[0],403)
                    self.assertEqual(call('/api/state')[0],401)
                    with connect(db) as c:c.execute('UPDATE auth_users SET active=0')
                    self.assertEqual(call('/api/ready'),(503,{'status':'NOT_READY'}))
                    proc.send_signal(signal.SIGTERM); out,err=proc.communicate(timeout=10)
                    self.assertEqual(proc.returncode,0,err); self.assertIn('dqr_stopped',out)
                finally:
                    if proc.poll() is None:proc.kill();proc.communicate()
    def test_container_listen_requires_explicit_opt_in(self):
        env={k:v for k,v in os.environ.items() if k!='DQR_CONTAINER_STAGING'}
        p=subprocess.run([sys.executable,'-B',str(ROOT/'tenant_server.py'),'--container-listen'],capture_output=True,env=env,timeout=5)
        self.assertNotEqual(p.returncode,0)
        self.assertIn(b'DQR_CONTAINER_STAGING',p.stderr)
