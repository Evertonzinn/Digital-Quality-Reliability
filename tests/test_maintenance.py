import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from server import Store, Auth, connect
from tenancy import Catalog, exclusive
from auth import new_totp_secret
from credential_vault import read_key
import maintenance
import retention


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.catalog=Catalog(self.root,connect)
        self.db=self.catalog.database('local');self.store=Store(self.db,'http://127.0.0.1:12345')
        self.store.availability.create('Monitor','example.com',True)
        self.now=datetime(2026,12,8,tzinfo=timezone.utc)
        for stamp,ms in [('2026-01-01',100),('2026-01-01',300),('2026-12-01',200)]:
            with connect(self.db) as c: c.execute("INSERT INTO availability_runs(host,created_at,status,http,duration_ms) VALUES ('example.com',?,'OK',200,?)",(stamp+'T00:00:00+00:00',ms))

    def test_aggregation_atomic_and_no_double_count(self):
        b=self.root/'backup.sqlite3';self.assertEqual(maintenance.snapshot(self.db,self.now)['archived_samples'],0)
        self.assertEqual(retention.apply(self.db,b,90,self.now)['deleted'],2)
        info=maintenance.snapshot(self.db,self.now);self.assertEqual(info['plan']['total'],1);self.assertEqual(info['archived_samples'],2)
        self.assertEqual(info['daily'][0]['duration_sum'],400);self.assertEqual(info['daily'][0]['min_ms'],100);self.assertEqual(info['daily'][0]['max_ms'],300)
        self.assertEqual(retention.apply(self.db,self.root/'unused.sqlite3',90,self.now)['deleted'],0)
        with connect(self.db) as c:c.execute("INSERT INTO availability_runs(host,created_at,status,http,duration_ms) VALUES ('example.com','2026-01-01T00:00:01+00:00','OK',200,500)")
        # Keep latest ID even if timestamp is old; add current observation.
        with connect(self.db) as c:c.execute("INSERT INTO availability_runs(host,created_at,status,http,duration_ms) VALUES ('example.com','2026-12-02T00:00:00+00:00','OK',200,200)")
        retention.apply(self.db,self.root/'second.sqlite3',90,self.now)
        info=maintenance.snapshot(self.db,self.now);self.assertEqual(info['archived_samples'],3);self.assertEqual(info['daily'][0]['duration_sum'],900)

    def test_policy_is_per_database_and_inspection_readonly(self):
        self.catalog.create('alpha','Alpha',lambda db: Store(db,'http://127.0.0.1:12345'))
        other=self.catalog.database('alpha');maintenance.set_policy(self.db,180)
        self.assertEqual(maintenance.snapshot(self.db,self.now)['days'],180);self.assertEqual(maintenance.snapshot(other,self.now)['days'],90)
        self.assertEqual(maintenance.snapshot(other,self.now)['plan']['total'],0)
        self.store.availability.configure_schedule('example.com',5)
        cap=maintenance.snapshot(self.db,self.now)
        self.assertEqual(cap['scheduled_samples_per_day'],288)
        self.assertEqual(cap['days_until_cap'],round((10000-3)/288,2))
        with connect(other) as c:self.assertFalse(maintenance.has_table(c,'retention_policy'))
        with self.assertRaises(ValueError):maintenance.set_policy(self.db,29)

    def test_backup_restore_rehearsal_with_mfa_key(self):
        Auth(self.db,connect).create_user('admin','very-long-password-123','ADMIN',new_totp_secret())
        b=self.root/'backup.sqlite3';retention.backup_db(self.db,b)
        result=maintenance.verify_backup(b,self.db);self.assertEqual(result['encrypted_records_verified'],1);self.assertEqual(result['counts']['https'],3);self.assertFalse(result['promoted'])
        with self.assertRaises(ValueError):maintenance.verify_backup(b)
        other=self.root/'other.sqlite3';read_key(other,create=True)
        with self.assertRaises(ValueError):maintenance.verify_backup(b,other)
        with connect(self.db) as c:self.assertEqual(c.execute('SELECT count(*) FROM availability_runs').fetchone()[0],3)

    def test_cli_refuses_live_db_lock(self):
        cmd=[sys.executable,'-B',str(Path(maintenance.__file__)),'--data-dir',str(self.root),'--org','local','--set-days','180']
        with exclusive(self.db):
            p=subprocess.run(cmd,capture_output=True,text=True,timeout=10)
            self.assertNotEqual(p.returncode,0)
        self.assertEqual(maintenance.snapshot(self.db,self.now)['days'],90)

    def test_failure_does_not_archive_or_delete(self):
        from unittest.mock import patch
        with patch('retention.archive_candidates',side_effect=ValueError('test')):
            with self.assertRaises(ValueError):retention.apply(self.db,self.root/'backup.sqlite3',90,self.now)
        self.assertEqual(maintenance.snapshot(self.db,self.now)['plan']['total'],3)
        self.assertEqual(maintenance.snapshot(self.db,self.now)['archived_samples'],0)
