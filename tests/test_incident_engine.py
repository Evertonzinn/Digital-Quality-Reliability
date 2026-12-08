import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from server import Store, connect
from incident_engine import observe
from availability import bounded_probe

class IncidentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'db.sqlite3'; self.av=Store(self.db,'http://127.0.0.1:12345').availability
        self.host=self.av.create('Monitor','example.com',True)
        self.clock=datetime(2026,1,1,tzinfo=timezone.utc)
    def add(self,status='OK',ms=100,host=None,delta=60):
        self.clock+=timedelta(seconds=delta);host=host or self.host
        r={'host':host,'created_at':self.clock.isoformat(timespec='seconds'),'status':status,'http':200 if status=='OK' else None,'ip':None,'duration_ms':ms,'source':'MANUAL'}
        with connect(self.db) as c:
            r['id']=c.execute('INSERT INTO availability_runs(host,created_at,status,http,ip,duration_ms,source) VALUES (?,?,?,?,?,?,?)',tuple(r.values())).lastrowid
            observe(c,r)
        return r
    def items(self):return self.av.snapshot()['https_incidents']['items']
    def test_failure_ack_recovery_and_no_duplicates(self):
        first=self.add('TIMEOUT');self.assertEqual(self.items(),[])
        confirmed=self.add('HTTP_ERROR');i=self.items()[0];self.assertEqual((i['first_run'],i['confirmed_run'],i['severity']),(first['id'],confirmed['id'],'HIGH'))
        self.av.acknowledge_incident(i['id']);self.add('NETWORK_ERROR');self.assertEqual(len(self.items()),1);self.assertEqual(self.items()[0]['state'],'ACK')
        self.add();self.add('REDIRECT');self.add();self.assertEqual(self.items()[0]['state'],'ACK');self.add();self.assertEqual(self.items()[0]['state'],'RESOLVED')
        self.add('TLS_ERROR');self.add('TLS_ERROR');self.assertEqual(len(self.items()),2)
    def test_latency_hysteresis_and_separate_types(self):
        self.add(ms=1000);self.add(ms=1200);self.add(ms=900);self.add(ms=1200);self.add(ms=1300);self.assertFalse(self.items());self.add(ms=1500)
        self.assertEqual(self.items()[0]['kind'],'LATENCY');self.add('TIMEOUT');self.add('TIMEOUT');self.assertEqual({i['kind'] for i in self.items()},{'LATENCY','HTTPS_FAILURE'})
        self.add(ms=799);self.add(ms=800);self.assertEqual(next(i for i in self.items() if i['kind']=='LATENCY')['state'],'OPEN');self.add(ms=500);self.add(ms=500);self.assertTrue(all(i['state']=='RESOLVED' for i in self.items()))
    def test_gap_and_restart(self):
        self.add('TLS_ERROR');self.add('TLS_ERROR',delta=901);self.assertFalse(self.items());self.av=Store(self.db,'http://127.0.0.1:12345').availability;self.add('TLS_ERROR');self.assertEqual(len(self.items()),1)
        self.add();self.add(delta=901);self.assertEqual(self.items()[0]['state'],'OPEN');self.add();self.assertEqual(self.items()[0]['state'],'RESOLVED')
    def test_state_changes_reset_streaks_and_keep_incidents(self):
        self.add('TIMEOUT');self.av.set_state(self.host,'PAUSED');self.av.set_state(self.host,'ACTIVE',True);self.add('TIMEOUT');self.assertFalse(self.items());self.add('TIMEOUT');self.av.set_state(self.host,'ARCHIVED');self.assertEqual(self.items()[0]['state'],'OPEN');self.av.set_state(self.host,'ACTIVE',True);self.add();self.av.configure_schedule(self.host,5);self.add();self.assertEqual(self.items()[0]['state'],'OPEN');self.add();self.assertEqual(self.items()[0]['state'],'RESOLVED')
    def test_host_isolation_and_unknown(self):
        other=self.av.create('B','other.com',True);self.add('TIMEOUT');self.add('TIMEOUT',host=other);self.add('BLOCKED');self.add('TIMEOUT');self.assertFalse(self.items());self.add('TIMEOUT',host=other);self.assertEqual(self.items()[0]['host'],other)
        with self.assertRaises(ValueError):self.av.acknowledge_incident(True)
    def test_transaction_and_new_measurements_only(self):
        with connect(self.db) as c:
            c.execute("INSERT INTO availability_runs(host,created_at,status,duration_ms,source) VALUES (?,?,?,?,'MANUAL')",(self.host,'2025-01-01T00:00:00+00:00','TIMEOUT',10))
        self.assertFalse(self.items())
        result={'status':'TIMEOUT','http':None,'ip':None,'duration_ms':100}
        with patch('availability.bounded_probe',return_value=result.copy()),patch('incident_engine.observe',side_effect=RuntimeError('rollback')):
            with self.assertRaises(RuntimeError):self.av.run(self.host)
        self.assertEqual(self.av.snapshot()['run_count'],1)
        self.av.last.clear()
        with patch('availability.bounded_probe',return_value=result.copy()):self.av.run(self.host)
        self.assertFalse(self.items())
    def test_isolated_probe_entrypoint(self):
        self.assertEqual(bounded_probe('localhost')['status'],'BLOCKED')

if __name__=='__main__':unittest.main()
