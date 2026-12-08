import json, os, tempfile, unittest, time
from pathlib import Path
from unittest.mock import patch, MagicMock
from server import Store, connect
import notifications as n
import credential_vault as v

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.db=Path(t.name)/'db.sqlite3'
        self.av=Store(self.db,'http://127.0.0.1:12345').availability
        self.a=self.av.create('A','example.com',True);self.b=self.av.create('B','other.com',True)
        self.fields={'token':'123456789:'+'x'*35,'chat':'-12345678'}
        env=patch.dict(os.environ,{},clear=True);env.start();self.addCleanup(env.stop)
    def save(self,h=None,fields=None): n.save_integration(self.av,h or self.a,'TELEGRAM',fields or self.fields,True)
    def test_encrypted_and_isolated(self):
        self.save();self.save(self.b,{**self.fields,'chat':'-98765432'})
        self.assertEqual(v.key_path(self.db).stat().st_mode&0o777,0o600)
        with connect(self.db) as c:
            self.assertEqual(n.resolve(c,self.db,self.a,'TELEGRAM',{})['chat'],self.fields['chat'])
            self.assertEqual(n.resolve(c,self.db,self.b,'TELEGRAM',{})['chat'],'-98765432')
            row=c.execute('SELECT * FROM notification_integrations WHERE host=?',(self.a,)).fetchone()
            self.assertIsNone(v.unseal(self.db,{**dict(row),'host':self.b}))
        for secret in self.fields.values():
            self.assertNotIn(secret.encode(),self.db.read_bytes());self.assertNotIn(secret,json.dumps(self.av.snapshot()))
        self.assertEqual(self.av.snapshot()['notifications']['preferences'],[])
        other=Store(self.db,'http://127.0.0.1:12345').availability
        self.assertTrue(other.snapshot()['notifications']['integrations'][0]['ready'])
    def test_rotation_cancels_and_requires_opt_in(self):
        self.save();n.configure(self.av,self.a,'TELEGRAM',True);n.enqueue_test(self.av,self.a,'TELEGRAM')
        job=n.claim(self.av,{},int(time.time()),with_config=True);self.assertEqual(job[4]['chat'],self.fields['chat'])
        n.finish(self.av,job,'RETRY',int(time.time()))
        self.save(fields={**self.fields,'chat':'-98765432'})
        snap=self.av.snapshot()['notifications'];self.assertEqual(snap['items'][0]['state'],'CANCELLED');self.assertFalse(snap['preferences'])
        self.assertIsNone(n.claim(self.av,{},int(time.time())+120))
        self.assertEqual(job[4]['chat'],self.fields['chat'])
    def test_missing_key_no_fallback(self):
        self.save();n.configure(self.av,self.a,'TELEGRAM',True);n.enqueue_test(self.av,self.a,'TELEGRAM');v.key_path(self.db).unlink()
        with patch.dict(os.environ,{'DQR_TELEGRAM_TOKEN':self.fields['token'],'DQR_TELEGRAM_CHAT':self.fields['chat']}):
            self.assertFalse(self.av.snapshot()['notifications']['integrations'][0]['ready'])
            self.assertIsNone(n.claim(self.av,n.configuration(),int(time.time())))
            with self.assertRaises(ValueError):self.save()
        self.assertFalse(v.key_path(self.db).exists())
    def test_validation_and_permissions(self):
        for fields in [{**self.fields,'chat':'abc'}, {**self.fields,'token':'bad'}, {**self.fields,'extra':'x'}]:
            with self.assertRaises(ValueError):self.save(fields=fields)
        with self.assertRaises(ValueError):n.save_integration(self.av,self.a,'TELEGRAM',self.fields,False)
        self.assertFalse(v.key_path(self.db).exists());self.save();v.key_path(self.db).chmod(0o644)
        with self.assertRaises(ValueError):self.save()
    def test_smtp_587_tls_before_auth(self):
        fields={'host':'smtp.example.com','port':'587','sender':'from@example.com','recipient':'to@example.com','user':'user','password':'secret'}
        conf=n.validate_fields('EMAIL',fields);self.assertEqual(conf['port'],587)
        for port in ['25','123','bad']:
            with self.assertRaises(ValueError):n.validate_fields('EMAIL',{**fields,'port':port})
        payload={'event':'TEST','event_id':'abc','host':self.a,'incident_id':None}
        calls=[]
        with patch('availability.public_ipv4',return_value='8.8.8.8'),patch('smtplib.SMTP.__init__',return_value=None),patch('smtplib.SMTP.ehlo'),patch('smtplib.SMTP.starttls',side_effect=lambda **kw:calls.append('TLS')),patch('smtplib.SMTP.login',side_effect=lambda *a:calls.append('AUTH')),patch('smtplib.SMTP.send_message',return_value={}),patch('smtplib.SMTP.close'):
            self.assertEqual(n.deliver('EMAIL',payload,conf),'ACCEPTED');self.assertEqual(calls,['TLS','AUTH'])
    def test_worker_uses_claimed_configuration(self):
        self.save();n.configure(self.av,self.a,'TELEGRAM',True);n.enqueue_test(self.av,self.a,'TELEGRAM')
        with patch('notifications.bounded_delivery',return_value='ACCEPTED') as send:
            self.assertTrue(n.NotificationWorker(self.av).tick());self.assertEqual(send.call_args.args[2]['chat'],self.fields['chat'])
        self.assertEqual(self.av.snapshot()['notifications']['items'][0]['state'],'ACCEPTED')
