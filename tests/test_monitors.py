import json
from contextlib import closing
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request
from http.server import ThreadingHTTPServer

from availability import monitor_host
from server import Store, Handler, ROOT

RESULT = {'status':'OK','http':200,'ip':'8.8.8.8','duration_ms':23}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name)/'db.sqlite3'
        self.store = Store(self.db,'http://127.0.0.1:12345')
        self.av = self.store.availability
    def tearDown(self):
        self.tmp.cleanup()

    def test_normalization_and_rejection(self):
        for v in ['https://EXAMPLE.COM/','example.com',' https://example.com ']:
            self.assertEqual(monitor_host(v),'example.com')
        for v in [None, 123, 'http://example.com','https://example.com:443','https://example.com/path','https://example.com?x=1','https://example.com/#x','https://user@example.com','https://example.com\\@evil.com','https://127.0.0.1','https://[::1]','https://169.254.169.254','https://host.local','https://example.com\n/','https://%65xample.com','https://example.com//','https://example.com.']:
            with self.subTest(v=v), self.assertRaises(ValueError): monitor_host(v)

    def test_create_authorization_validation_and_duplicates(self):
        for auth in [False,None,'true',1,[]]:
            with self.assertRaises(ValueError): self.av.create('Motora','https://example.com',auth)
        for name in ['', ' ', 'x'*81, 'invalid\nname', None]:
            with self.assertRaises(ValueError): self.av.create(name,'https://example.com',True)
        with patch('availability.bounded_probe') as probe:
            self.assertEqual(self.av.create('  Motora  ','https://EXAMPLE.com/',True),'example.com')
            with self.assertRaises(ValueError): self.av.create('Duplicado','example.com',True)
            probe.assert_not_called()
        row = self.av.snapshot()['monitors'][0]
        self.assertEqual((row['name'],row['state']),('Motora','ACTIVE'))
        self.assertIsNotNone(row['authorized_at'])

    def test_lifecycle_persistence_and_history(self):
        h=self.av.create('Original','https://example.com',True)
        with patch('availability.bounded_probe',return_value=RESULT.copy()): run=self.av.run(h)
        self.av.rename(h,'Novo nome')
        self.av.set_state(h,'PAUSED')
        with patch('availability.bounded_probe') as probe:
            with self.assertRaises(ValueError): self.av.run(h)
            probe.assert_not_called()
        # Compatibility flags cannot reactivate a paused target on restart.
        other=Store(self.db,'http://127.0.0.1:12345',[h]).availability
        self.assertEqual(other.snapshot()['hosts'],[])
        self.assertEqual(other.snapshot()['monitors'][0]['name'],'Novo nome')
        with self.assertRaises(ValueError): other.set_state(h,'ACTIVE',1)
        other.set_state(h,'ACTIVE',True)
        self.assertEqual(other.snapshot()['hosts'],[h])
        other.set_state(h,'ARCHIVED')
        with self.assertRaises(ValueError): other.set_state(h,'PAUSED')
        with self.assertRaises(ValueError): other.create('Duplicado',h,True)
        with self.assertRaises(ValueError): other.run(h)
        with self.assertRaises(ValueError): other.set_state(h,'UNKNOWN')
        with self.assertRaises(KeyError): other.rename('missing.com','Nome')
        reopened=Store(self.db,'http://127.0.0.1:12345',[h]).availability
        s=reopened.snapshot()
        self.assertEqual(s['monitors'][0]['state'],'ARCHIVED')
        self.assertEqual(s['runs'],[run]); self.assertEqual(s['latest'][h],run)
        reopened.set_state(h,'ACTIVE',True)
        self.assertEqual(reopened.snapshot()['runs'],[run])

    def test_import_legacy_data_without_granting_authorization(self):
        db=Path(self.tmp.name)/'legacy.sqlite3'
        with closing(sqlite3.connect(db)) as c, c:
            c.execute('CREATE TABLE availability_runs (id INTEGER PRIMARY KEY, host TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL, http INTEGER, ip TEXT, duration_ms INTEGER NOT NULL)')
            for host in ['example.com','other.com']:
                c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms) VALUES (?,?,?,?,?,?)',(host,'2026-01-01T00:00:00+00:00','OK',200,'8.8.8.8',10))
        av=Store(db,'http://127.0.0.1:12345').availability
        for m in av.snapshot()['monitors']:
            self.assertEqual(m['state'],'PAUSED');self.assertIsNone(m['authorized_at'])
        self.assertEqual(len(av.snapshot()['runs']),2)
        with patch('availability.bounded_probe') as probe:
            with self.assertRaises(ValueError): av.run('example.com')
            probe.assert_not_called()
        av.set_state('example.com','ACTIVE',True)
        reopened=Store(db,'http://127.0.0.1:12345').availability.snapshot()
        self.assertEqual(reopened['hosts'],['example.com']); self.assertEqual(len(reopened['monitors']),2)
        self.assertEqual(len(reopened['runs']),2)

    def test_limits_and_activation(self):
        with patch.object(self.av,'MAX_ACTIVE',2), patch.object(self.av,'MAX_MONITORS',3):
            self.av.create('A','a.com',True);self.av.create('B','b.com',True)
            with self.assertRaises(ValueError): self.av.create('C','c.com',True)
            self.av.set_state('a.com','PAUSED');self.av.create('C','c.com',True)
            with self.assertRaises(ValueError):self.av.set_state('a.com','ACTIVE',True)
            self.av.set_state('b.com','ARCHIVED')
            with self.assertRaises(ValueError):self.av.create('D','d.com',True)
            self.av.set_state('a.com','ACTIVE',True)
            self.assertEqual(set(self.av.snapshot()['hosts']),{'a.com','c.com'})

    def test_api_monitor_lifecycle_and_origin(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store;thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{srv.server_port}';op=build_opener(ProxyHandler({}))
            def req(path, data=None, origin=None):
                headers={'Content-Type':'application/json'} if data is not None else {}
                if origin: headers['Origin']=origin
                with op.open(Request(base+path,data=None if data is None else json.dumps(data).encode(),headers=headers),timeout=5) as r:
                    return r.status,json.load(r)
            root='/api/availability/monitors';data={'name':'Motora','url':'https://example.com/','authorized':True}
            try:
                for body,origin,code in [(data,'https://evil.example',403),({**data,'authorized':'true'},None,400),({**data,'url':'https://127.0.0.1'},None,400)]:
                    with self.assertRaises(HTTPError) as cm:req(root,body,origin)
                    self.assertEqual(cm.exception.code,code)
                self.assertEqual(req(root,data)[0],201)
                self.assertEqual(req(root+'/rename',{'host':'example.com','name':'ERP'})[0],200)
                self.assertEqual(req(root+'/state',{'host':'example.com','state':'PAUSED'})[0],200)
                with patch('availability.bounded_probe') as probe:
                    with self.assertRaises(HTTPError) as cm:req('/api/availability/run',{'host':'example.com'})
                    self.assertEqual(cm.exception.code,400);probe.assert_not_called()
                self.assertEqual(req(root+'/state',{'host':'example.com','state':'ACTIVE','authorized':True})[0],200)
                with patch('availability.bounded_probe',return_value=RESULT.copy()): self.assertEqual(req('/api/availability/run',{'host':'example.com'})[0],200)
                self.assertEqual(req(root+'/state',{'host':'example.com','state':'ARCHIVED'})[0],200)
                s=req('/api/availability')[1];self.assertEqual(s['monitors'][0]['name'],'ERP');self.assertEqual(s['monitors'][0]['state'],'ARCHIVED');self.assertEqual(len(s['runs']),1)
            finally:srv.shutdown();thread.join()

    def test_fresh_start_has_no_data(self):
        fresh = Path(self.tmp.name)/'fresh.sqlite3'
        with subprocess.Popen([sys.executable,'-B',str(ROOT/'server.py'),'--port','0','--db',str(fresh)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as proc:
            try:
                self.assertTrue(select.select([proc.stdout],[],[],8)[0],'Servidor não iniciou')
                base=proc.stdout.readline().strip().split('DQR laboratório: ',1)[1]
                op=build_opener(ProxyHandler({}))
                with self.assertRaises(HTTPError) as denied: op.open(base+'/api/state',timeout=5)
                self.assertEqual(denied.exception.code,401)
                with op.open(base+'/',timeout=5) as res: self.assertIn(b'Acessar workspace',res.read())
                # Storage remains empty; production HTTP access is now authenticated.
                fresh_store=Store(fresh,'http://127.0.0.1:12345')
                data=fresh_store.snapshot()
                for key in ('journeys','runs','incidents'):
                    self.assertEqual(data[key],[])
                availability=fresh_store.availability.snapshot()
                for key in ('monitors','hosts','runs'):
                    self.assertEqual(availability[key],[])
                self.assertEqual(availability['latest'],{})
            finally:
                if proc.poll() is None: proc.send_signal(signal.SIGINT)
                proc.communicate(timeout=8)

    def test_double_interrupt_shutdown(self):
        with subprocess.Popen([sys.executable,str(ROOT/'server.py'),'--port','0','--db',str(self.db)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as proc:
            try:
                self.assertTrue(select.select([proc.stdout],[],[],8)[0],'Servidor não iniciou')
                self.assertIn('DQR laboratório:',proc.stdout.readline())
                proc.send_signal(signal.SIGINT)
                # Wait briefly so the first handler has entered cleanup.
                import time;time.sleep(0.05)
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                out,err=proc.communicate(timeout=8)
                self.assertEqual(proc.returncode,0,err);self.assertNotIn('Traceback',err)
            finally:
                if proc.poll() is None:proc.kill();proc.communicate()

if __name__=='__main__':unittest.main()
