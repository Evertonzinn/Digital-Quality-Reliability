import json, tempfile, threading, unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from server import Store, trace_probe, Handler, LabServer
from lab.lab import EXPECTED

class Showcase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lab=LabServer(); cls.lt=threading.Thread(target=cls.lab.serve_forever,daemon=True); cls.lt.start(); cls.base=f'http://127.0.0.1:{cls.lab.server_port}'
    @classmethod
    def tearDownClass(cls): cls.lab.shutdown(); cls.lab.server_close(); cls.lt.join()
    def setUp(self): self.tmp=tempfile.TemporaryDirectory(); self.path=Path(self.tmp.name)/'db.sqlite3'; self.store=Store(self.path,self.base)
    def tearDown(self): self.tmp.cleanup()
    def test_six_protocol_modes(self):
        for mode,expected in EXPECTED.items():
            with self.subTest(mode=mode):
                r=trace_probe(self.base,mode); self.assertEqual(r['status'],expected); self.assertEqual(r['steps'][0]['state'],'PASS'); self.assertTrue(r['token'].startswith('DQR-LAB-'))
    def test_incident_lifecycle_and_persistence(self):
        i=self.store.create('Form','Client','silent_drop'); self.store.run(i); self.store.run(i); s=self.store.snapshot(); self.assertEqual(len(s['incidents']),1); incident=s['incidents'][0]; self.assertEqual(incident['status'],'OPEN'); self.store.ack(incident['id']); self.assertEqual(self.store.snapshot()['incidents'][0]['status'],'ACK'); self.store.mode(i,'healthy'); self.store.run(i); self.assertEqual(Store(self.path,self.base).snapshot()['incidents'][0]['status'],'RESOLVED'); self.assertEqual(len(self.store.snapshot()['runs']),3)
    def test_inconclusive_not_success(self):
        i=self.store.create('Form','Client','destination_unavailable'); r=self.store.run(i); self.assertEqual(r['status'],'INCONCLUSIVE'); self.assertIsNone(r['receipt_count']); self.assertEqual(self.store.snapshot()['incidents'][0]['kind'],'INCONCLUSIVE')
    def test_invalid_and_external_target(self):
        for mode in ['https://example.com','bad',None]:
            with self.assertRaises(ValueError): self.store.create('x','y',mode)
        with self.assertRaises(ValueError): trace_probe('https://example.com:443','healthy')
        with self.assertRaises(KeyError): self.store.run(999)
    def test_seed_idempotent(self):
        self.store.seed(); self.store.seed(); s=self.store.snapshot(); self.assertEqual(len(s['journeys']),5); self.assertEqual(len(s['runs']),5)
    def test_api_and_security_boundaries(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store; t=threading.Thread(target=srv.serve_forever,daemon=True); t.start(); base=f'http://127.0.0.1:{srv.server_port}'; op=build_opener(ProxyHandler({}))
            def req(path,data=None,headers=None):
                h=headers or {}; body=None if data is None else json.dumps(data).encode();
                if body is not None: h={'Content-Type':'application/json',**h}
                with op.open(Request(base+path,data=body,headers=h),timeout=5) as r: return r.status,r.read()
            try:
                self.assertIn(b'DQR | Opera',req('/')[1]); self.assertEqual(req('/api/health')[0],200)
                jid=json.loads(req('/api/journeys',{'name':'Test','client':'Test','mode':'duplicate'})[1])['id']; self.assertEqual(json.loads(req(f'/api/journeys/{jid}/run',{})[1])['result']['status'],'DUPLICATE_DELIVERY')
                self.assertEqual(len(json.loads(req('/api/state')[1])['runs']),1)
                for headers in [{'Host':'evil.example'},{'Origin':'https://evil.example'},{'Content-Type':'text/plain'}]:
                    with self.assertRaises(HTTPError) as ctx: req('/api/journeys',{},headers)
                    self.assertIn(ctx.exception.code,(403,415))
                with self.assertRaises(HTTPError) as ctx: req('/api/journeys',{'name':'x','client':'y','mode':'https://example.com'})
                self.assertEqual(ctx.exception.code,400)
            finally: srv.shutdown(); t.join()
if __name__=='__main__': unittest.main(verbosity=2)
