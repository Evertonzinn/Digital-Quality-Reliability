import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer

from server import Store, Handler, connect
from scheduler import Scheduler

RESULT = {'status':'OK','http':200,'ip':'8.8.8.8','duration_ms':20}


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name)/'test.sqlite3'
        self.av = Store(self.db,'http://127.0.0.1:12345').availability
        self.host = self.av.create('Site','example.com',True)
        self.scheduler = Scheduler(self.av)

    def tearDown(self):
        self.scheduler.stop()
        self.tmp.cleanup()

    def due(self, host=None):
        with connect(self.db) as c:
            c.execute('UPDATE availability_schedules SET next_due=? WHERE host=?',(int(time.time())-3600,host or self.host))

    def row(self):
        return next(m for m in self.av.snapshot()['monitors'] if m['host']==self.host)

    def test_opt_in_and_validation(self):
        self.assertEqual(self.row()['interval_minutes'],0)
        self.assertIsNone(self.av.next_due_host())
        for bad in (True,False,None,'1',1.0,-1,2,120,{}):
            with self.subTest(bad=bad), self.assertRaises(ValueError): self.av.configure_schedule(self.host,bad)
        with self.assertRaises(KeyError): self.av.configure_schedule('missing.com',1)
        with patch('availability.bounded_probe') as probe:
            self.av.configure_schedule(self.host,1)
            self.assertIsNotNone(self.row()['next_run_at'])
            self.assertFalse(self.scheduler.tick())
            probe.assert_not_called()
        self.av.configure_schedule(self.host,0)
        self.assertEqual(self.row()['interval_minutes'],0)

    def test_recovery_without_catchup_and_source(self):
        self.av.configure_schedule(self.host,1); self.due()
        self.av = Store(self.db,'http://127.0.0.1:12345').availability
        self.scheduler = Scheduler(self.av)
        with patch('availability.bounded_probe',return_value=RESULT.copy()) as probe:
            self.assertTrue(self.scheduler.tick())
            self.assertFalse(self.scheduler.tick())
            probe.assert_called_once_with(self.host)
        self.assertEqual(self.av.snapshot()['runs'][0]['source'],'SCHEDULED')
        self.assertEqual(self.row()['interval_minutes'],1)
        self.assertIsNone(self.av.next_due_host())

    def test_pause_archive_and_reactivation(self):
        self.av.configure_schedule(self.host,1);self.due()
        self.av.set_state(self.host,'PAUSED')
        with patch('availability.bounded_probe') as probe:
            self.assertFalse(self.scheduler.tick());probe.assert_not_called()
        self.assertIsNone(self.row()['next_run_at'])
        self.av.set_state(self.host,'ACTIVE',True)
        self.assertIsNone(self.av.next_due_host());self.due()
        self.av.set_state(self.host,'ARCHIVED')
        with self.assertRaises(ValueError): self.av.configure_schedule(self.host,5)
        self.assertFalse(self.scheduler.tick())
        self.av.set_state(self.host,'ACTIVE',True)
        self.assertEqual(self.row()['interval_minutes'],1)
        self.assertIsNone(self.av.next_due_host())

    def test_manual_reschedules_and_due_is_rechecked(self):
        self.av.configure_schedule(self.host,1);self.due()
        with patch('availability.bounded_probe',return_value=RESULT.copy()) as probe:
            result=self.av.run(self.host)
            self.assertEqual(result['source'],'MANUAL')
            with self.assertRaises(ValueError):self.av.run(self.host,scheduled=True)
            probe.assert_called_once()
        self.assertIsNone(self.av.next_due_host())

    def test_shared_lock_blocks_overlap(self):
        self.av.configure_schedule(self.host,1);self.due()
        with patch('availability.bounded_probe') as probe:
            with self.av.lock:
                with self.assertRaises(ValueError):self.scheduler.tick()
                with self.assertRaises(ValueError):self.av.run(self.host)
            probe.assert_not_called()

    def test_history_limit_is_not_deleted(self):
        self.av.configure_schedule(self.host,1);self.due()
        with patch.object(self.av,'MAX_RUNS',0),patch('availability.bounded_probe') as probe:
            self.assertFalse(self.scheduler.tick());probe.assert_not_called()
            with self.assertRaises(ValueError):self.av.run(self.host)
        self.assertEqual(self.av.snapshot()['run_count'],0)

    def test_worker_runs_without_browser_and_stops(self):
        self.av.configure_schedule(self.host,1);self.due()
        observed=threading.Event()
        def simulated(host):
            observed.set();return RESULT.copy()
        with patch('availability.bounded_probe',side_effect=simulated):
            self.scheduler.start()
            self.assertTrue(observed.wait(3))
            self.scheduler.stop()
        self.assertFalse(self.scheduler.thread.is_alive())
        self.assertEqual(self.av.snapshot()['runs'][0]['source'],'SCHEDULED')

    def test_api_schedule_and_origin(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=Store(self.db,'http://127.0.0.1:12345')
            thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
            def req(value,origin=None):
                headers={'Content-Type':'application/json'}
                if origin:headers['Origin']=origin
                body=json.dumps({'host':self.host,'interval_minutes':value}).encode()
                with urlopen(Request(f'http://127.0.0.1:{srv.server_port}/api/availability/monitors/schedule',body,headers),timeout=5) as r:return r.status
            try:
                for value,origin,status in [(True,None,400),(1,'https://other.com',403)]:
                    with self.assertRaises(HTTPError) as ctx:req(value,origin)
                    self.assertEqual(ctx.exception.code,status)
                self.assertEqual(req(5),200);self.assertEqual(self.row()['interval_minutes'],5)
                self.assertEqual(req(0),200);self.assertEqual(self.row()['interval_minutes'],0)
            finally:srv.shutdown();thread.join()
