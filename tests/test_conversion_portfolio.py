import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from server import Store, Handler, connect
import conversion, portfolio
from browser_engine import normalize_result

class IncrementTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Path(self.tmp.name)/'db.sqlite3'; self.s=Store(self.db,'http://127.0.0.1:12345'); self.av=self.s.availability
        self.av.create('A','example.com',True); self.av.create('B','example.org',True)
    def tearDown(self): self.tmp.cleanup()
    def snap(self):
        with connect(self.db) as c:return conversion.snapshot(c),portfolio.snapshot(c)
    def test_check_scope_archive_and_validation(self):
        for selector in ('#x, #y','input[value=secret]','javascript:alert(1)','*','a:has(b)','x\n','[x="y"]','a'*119+'!'):
            with self.subTest(selector=selector),self.assertRaises(ValueError):conversion.add_check(self.av,'example.com','Form',selector,True)
        with self.assertRaises(ValueError): conversion.add_check(self.av,'example.com','Form','form#contact',False)
        i=conversion.add_check(self.av,'example.com','Form','form#contact',True)
        with self.assertRaises(ValueError):conversion.add_check(self.av,'example.com','Duplicate','form#contact',True)
        with connect(self.db) as c:
            self.assertEqual([i],[r['id'] for r in conversion.checks_for(c,'example.com')]);self.assertEqual([],conversion.checks_for(c,'example.org'))
        conversion.archive_check(self.av,i)
        self.assertEqual(self.snap()[0]['checks'][0]['active'],0)
        self.av.set_state('example.com','PAUSED')
        with self.assertRaises(ValueError):conversion.add_check(self.av,'example.com','Paused','button',True)
    def test_worker_observation_normalization(self):
        checks=[{'id':1,'name':'Form','selector':'form'},{'id':2,'name':'Button','selector':'button'}]
        raw=[{'id':1,'count':0},{'id':2,'count':2},{'id':3,'count':5}]
        self.assertEqual([r['state'] for r in conversion.normalize_checks(raw,checks,True)],['ABSENT','PRESENT'])
        self.assertEqual([r['state'] for r in conversion.normalize_checks(raw,checks,False)],['INCONCLUSIVE']*2)
        self.assertEqual(conversion.normalize_checks([{'id':1,'count':False}],checks,True)[0]['state'],'INCONCLUSIVE')
        self.assertEqual(conversion.normalize_checks([{'id':1,'count':2},{'id':1,'count':3}],checks,True)[0]['state'],'INCONCLUSIVE')
        value={'http':200,'navigation':True,'body_present':True,'requests':1,'blocked':1,'failed':0,'http_errors':0,'js_errors':0,'functional_checks':raw}
        st,e,_=normalize_result(value,checks);self.assertEqual(st,'PARTIAL');self.assertTrue(all(r['state']=='INCONCLUSIVE' for r in e['functional_checks']))
    def test_browser_reads_only_configured_host(self):
        i=conversion.add_check(self.av,'example.com','Form','form',True)
        with patch('browser_engine.available',return_value=True),patch('browser_engine.execute',return_value=('INCONCLUSIVE',{'reason':'worker disabled'},None)) as exe:
            r=self.s.browser.run('example.com',True)
            self.assertEqual(exe.call_args.args[2][0]['id'],i)
            self.assertEqual(self.s.browser.snapshot()['runs'][0]['evidence']['functional_checks'][0]['state'],'INCONCLUSIVE')
    def test_receipt_idempotency_duplicates_expiry_and_secrets(self):
        now=1000;d=conversion.new_challenge(self.av,'example.com','Delivery',True,now)
        with self.assertRaises(ValueError): conversion.new_challenge(self.av,'example.com','Duplicate',True,now)
        with self.assertRaises(ValueError): conversion.receipt(self.av,d['id'],'A'*43,'event1',now+1)
        self.assertEqual(conversion.receipt(self.av,d['id'],d['token'],'event1',now+1),{'accepted':True,'replay':False})
        self.assertTrue(conversion.receipt(self.av,d['id'],d['token'],'event1',now+2)['replay'])
        with connect(self.db) as c:
            s=conversion.snapshot(c,now+2);self.assertEqual(s['challenges'][0]['state'],'RECEIPT_OBSERVED');self.assertNotIn(d['token'],json.dumps(s));self.assertNotIn('token_hash',json.dumps(s))
            self.assertNotEqual(c.execute('SELECT token_hash FROM conversion_challenges').fetchone()[0],d['token'])
        conversion.receipt(self.av,d['id'],d['token'],'event2',now+3)
        with connect(self.db) as c:self.assertEqual(conversion.snapshot(c,now+3)['challenges'][0]['state'],'DUPLICATE')
        with self.assertRaises(ValueError):conversion.receipt(self.av,d['id'],d['token'],'event3',now+conversion.TTL)
    def test_receipt_cancelled_by_pause_and_missing_not_loss(self):
        d=conversion.new_challenge(self.av,'example.com','Delivery',True)
        self.av.set_state('example.com','PAUSED');self.av.set_state('example.com','ACTIVE',True)
        with self.assertRaises(ValueError): conversion.receipt(self.av,d['id'],d['token'],'event1')
        self.assertEqual(self.snap()[0]['challenges'][0]['state'],'CANCELLED')
        d=conversion.new_challenge(self.av,'example.org','Delivery',True,1000)
        with connect(self.db) as c:
            s=conversion.snapshot(c,1900);self.assertEqual(next(x for x in s['challenges'] if x['id']==d['id'])['state'],'NOT_OBSERVED')
    def test_portfolio_persistence_and_history_preservation(self):
        i=portfolio.create(self.av,'Cliente A');j=portfolio.create(self.av,'Cliente B')
        with self.assertRaises(ValueError):portfolio.create(self.av,'cliente a')
        with self.assertRaises(KeyError):portfolio.assign(self.av,'unknown.org',i)
        with self.assertRaises(ValueError):portfolio.assign(self.av,'example.com',999)
        portfolio.assign(self.av,'example.com',i)
        with self.assertRaises(ValueError):portfolio.archive(self.av,i)
        portfolio.assign(self.av,'example.com',j);portfolio.archive(self.av,i)
        with self.assertRaises(ValueError):portfolio.assign(self.av,'example.org',i)
        Store(self.db,'http://127.0.0.1:12345')
        self.assertEqual(self.snap()[1]['assignments'],{'example.com':j});portfolio.assign(self.av,'example.com',None)
        self.assertEqual(self.snap()[1]['assignments'],{});self.assertEqual(len(self.av.snapshot()['monitors']),2)
    def test_api_receipt_and_local_origin(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.s;t=threading.Thread(target=srv.serve_forever,daemon=True);t.start();op=build_opener(ProxyHandler({}));base=f'http://127.0.0.1:{srv.server_port}'
            def post(path,d,origin=None):
                headers={'Content-Type':'application/json'}
                if origin: headers['Origin']=origin
                with op.open(Request(base+path,data=json.dumps(d).encode(),headers=headers),timeout=5) as r:return json.load(r)
            try:
                d=post('/api/conversion/challenges',{'host':'example.com','name':'Test','confirmed':True});data={'id':d['id'],'token':d['token'],'event_id':'test-123'}
                with self.assertRaises(HTTPError) as e:post('/api/conversion/receipt',data,'https://evil.org')
                self.assertEqual(e.exception.code,403);self.assertTrue(post('/api/conversion/receipt',data)['accepted'])
                with op.open(base+'/api/availability') as r:s=json.load(r)
                self.assertNotIn(d['token'],json.dumps(s));self.assertEqual(s['conversion']['challenges'][0]['receipt_count'],1)
                cid=post('/api/portfolio/clients',{'name':'Client'})['id'];self.assertTrue(post('/api/portfolio/assign',{'host':'example.com','client_id':cid})['ok'])
            finally:srv.shutdown();t.join()
