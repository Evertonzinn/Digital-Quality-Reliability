import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch, MagicMock
from http.server import ThreadingHTTPServer
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError
import threading

from server import Store, connect, Handler
from incident_engine import observe
import notifications as n

ENV={'DQR_WEBHOOK_URL':'https://example.com/hooks/dqr','DQR_WEBHOOK_SECRET':'x'*40,'DQR_TELEGRAM_TOKEN':'123456789:'+'x'*35,'DQR_TELEGRAM_CHAT':'-123456','DQR_SMTP_HOST':'smtp.example.com','DQR_SMTP_FROM':'from@example.com','DQR_SMTP_TO':'to@example.com','DQR_SMTP_USER':'user','DQR_SMTP_PASSWORD':'test-secret'}

class NotificationTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.db=Path(t.name)/'db.sqlite3'
        env=patch.dict(os.environ,ENV,clear=True);env.start();self.addCleanup(env.stop)
        self.store=Store(self.db,'http://127.0.0.1:12345');self.av=self.store.availability;self.host=self.av.create('Site','example.com',True)
        self.clock=datetime(2026,1,1,tzinfo=timezone.utc)
    def add(self,status='OK',ms=100):
        self.clock+=timedelta(seconds=60);r=dict(host=self.host,created_at=self.clock.isoformat(),status=status,http=200 if status=='OK' else None,ip=None,duration_ms=ms,source='MANUAL')
        with connect(self.db) as c:
            r['id']=c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms,source) VALUES (?,?,?,?,?,?,?)',tuple(r.values())).lastrowid
            observe(c,r)
        return r
    def items(self):return self.av.snapshot()['notifications']['items']
    def opt(self,ch='WEBHOOK'):n.configure(self.av,self.host,ch,True)
    def test_opt_in_no_backfill_transaction_and_recovery(self):
        self.add('TIMEOUT');self.add('TIMEOUT');self.assertEqual(self.items(),[])
        self.opt();self.add();self.add();self.assertEqual([x['event'] for x in self.items()],['RECOVERED'])
        self.add('TIMEOUT');self.add('TIMEOUT');self.add('TIMEOUT');self.assertEqual([x['event'] for x in self.items()],['OPENED','RECOVERED'])
        self.add();self.add();self.assertEqual([x['event'] for x in self.items()],['RECOVERED','OPENED','RECOVERED'])
        self.assertNotIn(ENV['DQR_WEBHOOK_SECRET'],json.dumps(self.av.snapshot()))
        self.assertNotIn(ENV['DQR_WEBHOOK_URL'],json.dumps(self.av.snapshot()))
    def test_rollback_does_not_create_outbox(self):
        self.opt();self.add('TIMEOUT');self.clock+=timedelta(seconds=60)
        with self.assertRaises(RuntimeError):
            with connect(self.db) as c:
                rid=c.execute("INSERT INTO availability_runs(host,created_at,status,duration_ms,source) VALUES (?,?,'TIMEOUT',100,'MANUAL')",(self.host,self.clock.isoformat())).lastrowid
                observe(c,dict(id=rid,host=self.host,created_at=self.clock.isoformat(),status='TIMEOUT',duration_ms=100));raise RuntimeError('rollback')
        self.assertEqual(self.items(),[]);self.assertEqual(self.av.snapshot()['https_incidents']['total'],0)
    def test_retry_order_and_idempotency(self):
        self.opt();self.add('TIMEOUT');self.add('TIMEOUT');self.add();self.add();conf=n.configuration();stamp=int(time.time())
        job=n.claim(self.av,conf,stamp);self.assertEqual(job[3]['event'],'OPENED');self.assertIsNone(n.claim(self.av,conf,stamp));n.finish(self.av,job,'RETRY',stamp)
        self.assertIsNone(n.claim(self.av,conf,stamp+59));second=n.claim(self.av,conf,stamp+60);self.assertEqual(second[3],job[3]);self.assertEqual(second[1],2)
        n.finish(self.av,second,'ACCEPTED',stamp+60);recovery=n.claim(self.av,conf,stamp+60);self.assertEqual(recovery[3]['event'],'RECOVERED');n.finish(self.av,recovery,'UNKNOWN',stamp+60)
        self.assertIsNone(n.claim(self.av,conf,stamp+3600));self.assertEqual(self.items()[0]['state'],'UNKNOWN');self.assertEqual(len(self.items()[1]['history']),2)
    def test_crash_claim_not_retried_after_restart(self):
        self.opt();n.enqueue_test(self.av,self.host,'WEBHOOK');stamp=int(time.time());job=n.claim(self.av,n.configuration(),stamp)
        av=Store(self.db,'http://127.0.0.1:12345').availability
        self.assertIsNone(n.claim(av,n.configuration(),stamp+61));self.assertEqual(self.items()[0]['state'],'UNKNOWN');n.finish(av,job,'ACCEPTED',stamp+62);self.assertEqual(self.items()[0]['state'],'UNKNOWN')
    def test_route_change_pause_disable_and_rate_limit(self):
        self.opt();n.enqueue_test(self.av,self.host,'WEBHOOK')
        with self.assertRaises(ValueError):n.enqueue_test(self.av,self.host,'WEBHOOK')
        with patch.dict(os.environ,{'DQR_WEBHOOK_URL':'https://other.com/changed'}):
            self.assertFalse(self.av.snapshot()['notifications']['preferences'][0]['ready']);self.assertIsNone(n.claim(self.av,n.configuration(),int(time.time())))
        self.assertEqual(self.items()[0]['state'],'CANCELLED');self.add('TIMEOUT');self.add('TIMEOUT');self.av.set_state(self.host,'PAUSED');self.av.set_state(self.host,'ACTIVE',True);self.assertEqual(self.items()[0]['state'],'CANCELLED')
        self.add();self.add();n.configure(self.av,self.host,'WEBHOOK',False);self.assertEqual(self.items()[0]['state'],'CANCELLED');self.assertFalse(self.av.snapshot()['notifications']['preferences'])
    def test_config_and_transport_contract(self):
        self.assertEqual(set(n.configuration()),set(n.CHANNELS));self.assertFalse(n.configuration({}))
        for url in ['http://example.com','https://127.0.0.1/','https://user@example.com','https://example.com:443','https://example.com/?x=1','https://example.com/#x']:
            self.assertNotIn('WEBHOOK',n.configuration({**ENV,'DQR_WEBHOOK_URL':url}))
        self.opt();n.enqueue_test(self.av,self.host,'WEBHOOK');job=n.claim(self.av,n.configuration(),int(time.time()));conf=n.configuration()['WEBHOOK'];conn=MagicMock();res=conn.getresponse.return_value.__enter__.return_value;res.status=200
        with patch('availability.public_ipv4',return_value='8.8.8.8') as dns,patch('availability.PinnedHTTPS',return_value=conn):
            self.assertEqual(n.deliver('WEBHOOK',job[3],conf),'ACCEPTED');args=conn.request.call_args;body=args.kwargs['body'];headers=args.kwargs['headers'];self.assertEqual(headers['Idempotency-Key'],job[3]['event_id']);self.assertEqual(headers['X-DQR-Signature'],'sha256='+hmac.new(conf['secret'].encode(),body,hashlib.sha256).hexdigest());dns.assert_called_once_with('example.com')
            res.status=302;self.assertEqual(n.deliver('WEBHOOK',job[3],conf),'FAILED');res.status=500;self.assertEqual(n.deliver('WEBHOOK',job[3],conf),'UNKNOWN');res.status=429;res.getheader.return_value='600';self.assertEqual(n.deliver('WEBHOOK',job[3],conf),'FAILED')
    def test_telegram_and_smtp_transport_contract(self):
        self.opt('TELEGRAM');n.enqueue_test(self.av,self.host,'TELEGRAM');job=n.claim(self.av,n.configuration(),int(time.time()));conf=n.configuration();conn=MagicMock();res=conn.getresponse.return_value.__enter__.return_value;res.status=200;res.read.return_value=b'{"ok":true}'
        with patch('availability.public_ipv4',return_value='8.8.8.8'),patch('availability.PinnedHTTPS',return_value=conn):
            self.assertEqual(n.deliver('TELEGRAM',job[3],conf['TELEGRAM']),'ACCEPTED');self.assertEqual(json.loads(conn.request.call_args.kwargs['body'])['chat_id'],ENV['DQR_TELEGRAM_CHAT']);res.read.return_value=b'{"ok":false}';self.assertEqual(n.deliver('TELEGRAM',job[3],conf['TELEGRAM']),'UNKNOWN')
        with patch('availability.public_ipv4',return_value='8.8.8.8'),patch('smtplib.SMTP_SSL.__init__',return_value=None),patch('smtplib.SMTP_SSL.login'),patch('smtplib.SMTP_SSL.send_message',return_value={}) as send,patch('smtplib.SMTP_SSL.close'):
            self.assertEqual(n.deliver('EMAIL',job[3],conf['EMAIL']),'ACCEPTED');self.assertEqual(send.call_args.kwargs['to_addrs'],[ENV['DQR_SMTP_TO']]);self.assertEqual(send.call_args.args[0]['Message-ID'],'<'+job[3]['event_id']+'@dqr.local>')
    def test_api_validation_and_worker(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store;t=threading.Thread(target=srv.serve_forever,daemon=True);t.start();base=f'http://127.0.0.1:{srv.server_port}';op=build_opener(ProxyHandler({}));path='/api/availability/notifications/'
            def req(endpoint,body):
                with op.open(Request(base+path+endpoint,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'}),timeout=5) as r:return r.status
            try:
                data={'host':self.host,'channel':'WEBHOOK','enabled':True}
                with self.assertRaises(HTTPError):req('preferences',{**data,'enabled':'true'})
                self.assertEqual(req('preferences',data),200);self.assertEqual(req('test',data),201)
                with patch('notifications.bounded_delivery',return_value='ACCEPTED') as send:
                    w=n.NotificationWorker(self.av);self.assertTrue(w.tick());self.assertFalse(w.tick());send.assert_called_once()
                self.assertEqual(self.items()[0]['state'],'ACCEPTED')
            finally:srv.shutdown();t.join()

if __name__=='__main__': unittest.main()
