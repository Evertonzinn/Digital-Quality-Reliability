import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from server import Store, connect
import retention

class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/'db.sqlite3';self.backup=Path(self.tmp.name)/'backup.sqlite3';self.store=Store(self.db,'http://127.0.0.1:12345');self.now=datetime(2026,12,8,tzinfo=timezone.utc)
        self.store.availability.create('A','example.com',True);self.store.availability.create('B','example.org',True)
        with connect(self.db) as c:
            for i,host,date in [(1,'example.com','2026-01-01'),(2,'example.com','2026-01-02'),(3,'example.com','2026-01-03'),(4,'example.com','2026-01-04'),(5,'example.com','2026-12-01'),(6,'example.org','2026-01-01')]:
                c.execute('INSERT INTO availability_runs(id,host,created_at,status,http,ip,duration_ms) VALUES (?,?,?,\'OK\',200,NULL,100)',(i,host,date+'T00:00:00+00:00'))
                c.execute('INSERT INTO availability_transport VALUES (?,\'{}\')',(i,))
            c.execute("INSERT INTO https_incidents(host,kind,severity,state,first_run,confirmed_run,last_run) VALUES ('example.com','LATENCY','MEDIUM','OPEN',1,2,2)")
            c.execute("INSERT INTO https_streaks VALUES ('example.com','LATENCY','GOOD',1,4,4)")
    def tearDown(self): self.tmp.cleanup()
    def test_dry_run_and_prune_with_backup(self):
        r=retention.inspect(self.db,90,self.now);self.assertEqual((r['total'],r['eligible'],r['protected_old']),(6,1,4));self.assertFalse(self.backup.exists())
        r=retention.apply(self.db,self.backup,90,self.now);self.assertEqual(r['deleted'],1);self.assertEqual(self.backup.stat().st_mode&0o777,0o600)
        with connect(self.db) as c:
            self.assertEqual([r[0] for r in c.execute('SELECT id FROM availability_runs ORDER BY id')],[1,2,4,5,6]);self.assertEqual(c.execute('SELECT count(*) FROM availability_transport').fetchone()[0],5);self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])
        with connect(self.backup) as c:self.assertEqual(c.execute('SELECT count(*) FROM availability_runs').fetchone()[0],6)
        self.assertEqual(retention.inspect(self.db,90,self.now)['eligible'],0)
    def test_existing_backup_blocks_all_changes(self):
        self.backup.write_text('do not overwrite')
        with self.assertRaises(FileExistsError):retention.apply(self.db,self.backup,90,self.now)
        self.assertEqual(retention.inspect(self.db,90,self.now)['total'],6);self.assertEqual(self.backup.read_text(),'do not overwrite')
    def test_invalid_retention_and_missing_db(self):
        with self.assertRaises(ValueError):retention.inspect(self.db,0,self.now)
        with self.assertRaises(Exception):retention.inspect(self.db.with_name('missing.db'),90,self.now)
        self.assertFalse(self.db.with_name('missing.db').exists())
