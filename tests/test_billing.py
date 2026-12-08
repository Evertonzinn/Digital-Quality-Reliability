import tempfile
import threading
import time
import unittest
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
from server import Store,connect
from scheduler import Scheduler
import billing

class BillingTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'db.sqlite3';self.av=Store(self.db,'http://127.0.0.1:12345').availability
        self.host=self.av.create('Site','example.com',True);self.now=int(time.time())
    def change(self,plan='START_V1',state='ACTIVE',end=None):
        with connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE');return billing.change(c,plan,state,self.now+86400 if end is None else end,self.now)
    def snap(self,now=None):
        with connect(self.db) as c:return billing.snapshot(c,now)
    def test_legacy_and_trial_expiry(self):
        self.assertEqual(self.snap()['contract']['plan'],'LOCAL');self.assertEqual(self.snap()['contracted_mrr_cents'],0)
        with self.assertRaises(ValueError):self.change(state='TRIAL',end=self.now+15*86400)
        rev=self.change(state='TRIAL');self.assertEqual(self.change(state='TRIAL'),rev)
        self.assertEqual(self.snap()['contracted_mrr_cents'],0)
        self.assertEqual(self.snap(self.now+86400)['contract']['effective_state'],'EXPIRED')
        with self.assertRaises(ValueError):self.change(state='TRIAL',end=self.now+2*86400)
        self.change();self.assertEqual(self.snap()['contracted_mrr_cents'],29900)
        self.assertEqual(self.snap()['contracted_arr_cents'],358800)
    def test_downgrade_preserves_monitors(self):
        self.change('AGENCY_V1')
        for i in range(5):self.av.create(str(i),f'm{i}.example.com',True)
        with self.assertRaises(ValueError):self.change()
        self.assertEqual(self.snap()['contract']['plan'],'AGENCY_V1')
        self.av.set_state('m4.example.com','PAUSED');self.change()
        self.assertEqual(len(self.av.snapshot()['monitors']),6)
        with self.assertRaises(ValueError):self.av.set_state('m4.example.com','ACTIVE',True)
        with self.assertRaises(ValueError):self.av.create('new','new.example.com',True)
    def test_quota_reservation_and_retention_independence(self):
        self.change()
        with connect(self.db) as c:c.execute('UPDATE billing_contract SET check_limit=1')
        with patch('availability.bounded_probe',side_effect=RuntimeError('crash')) as probe:
            with self.assertRaises(RuntimeError):self.av.run(self.host)
            probe.assert_called_once()
        self.assertEqual(self.snap()['attempts'],1);self.assertEqual(self.av.snapshot()['run_count'],0)
        new=Store(self.db,'http://127.0.0.1:12345').availability
        new.configure_schedule(self.host,1)
        with connect(self.db) as c:c.execute('UPDATE availability_schedules SET next_due=0')
        with patch('availability.bounded_probe') as probe:
            self.assertFalse(Scheduler(new).tick())
            with self.assertRaises(ValueError):new.run(self.host)
            probe.assert_not_called()
        self.change('AGENCY_V1');self.assertEqual(self.snap()['attempts'],1)
    def test_past_due_blocks_manual_and_scheduler_not_history(self):
        self.change();self.av.configure_schedule(self.host,1)
        with connect(self.db) as c:c.execute('UPDATE availability_schedules SET next_due=0')
        self.change(state='PAST_DUE')
        with patch('availability.bounded_probe') as probe:
            self.assertFalse(Scheduler(self.av).tick())
            with self.assertRaises(ValueError):self.av.run(self.host)
            probe.assert_not_called()
        self.assertEqual(self.av.snapshot()['monitors'][0]['host'],self.host)
        self.assertEqual(self.snap()['contracted_mrr_cents'],0)
        self.av.set_state(self.host,'PAUSED')
    def test_month_boundary_and_atomic_concurrency(self):
        self.change();now=int(datetime(2026,12,31,23,59,59,tzinfo=timezone.utc).timestamp())
        with connect(self.db) as c:
            c.execute('UPDATE billing_contract SET check_limit=1,ends_at=?',(now+86400,))
        gate=threading.Barrier(2);results=[]
        def worker():
            gate.wait()
            try:
                with connect(self.db) as c:
                    c.execute('BEGIN IMMEDIATE');billing.reserve(c,now)
                results.append(True)
            except ValueError:results.append(False)
        threads=[threading.Thread(target=worker) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(5)
        self.assertCountEqual(results,[True,False]);self.assertEqual(self.snap(now)['attempts'],1)
        with connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE');billing.reserve(c,now+1)
        self.assertEqual(self.snap(now+1)['attempts'],1)
        self.assertEqual(self.snap(now)['attempts'],1)
    def test_tenant_separation_and_no_automatic_charge(self):
        self.change();other=Path(self.tmp.name)/'other.sqlite3';Store(other,'http://127.0.0.1:12345')
        with connect(other) as c:self.assertEqual(billing.snapshot(c)['contract']['plan'],'LOCAL')
        self.assertEqual(self.snap()['contract']['plan'],'START_V1')
        with self.assertRaises(ValueError):self.change('LOCAL','LOCAL')

if __name__=='__main__':unittest.main()
