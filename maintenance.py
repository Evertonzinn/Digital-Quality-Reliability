"""Tenant-scoped storage inspection and explicit offline maintenance. No automatic deletion."""
import argparse
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from contextlib import closing
import retention
from tenancy import Catalog, exclusive, checked
from credential_vault import read_key, unseal

DEFAULT_DAYS = 90
WARNING_BYTES = 128 * 1024 * 1024


def has_table(c, name):
    return c.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?', (name,)).fetchone() is not None


def policy(c):
    if has_table(c, 'retention_policy'):
        row = c.execute('SELECT days FROM retention_policy WHERE id=1').fetchone()
        if row: return row[0]
    return DEFAULT_DAYS


def set_policy(db, days):
    retention.cutoff(days)
    with closing(retention.connection(db)) as c, c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('CREATE TABLE IF NOT EXISTS retention_policy(id INTEGER PRIMARY KEY CHECK(id=1),days INTEGER NOT NULL CHECK(days BETWEEN 30 AND 3650))')
        c.execute('INSERT INTO retention_policy VALUES (1,?) ON CONFLICT(id) DO UPDATE SET days=excluded.days', (days,))


def snapshot(db, now=None):
    """Read-only current tenant storage; never returns paths, credentials or other DBs."""
    with closing(retention.connection(db)) as c:
        c.row_factory = sqlite3.Row
        c.execute('BEGIN')
        days = policy(c)
        result = retention.plan(c, retention.cutoff(days, now))
        pages = c.execute('PRAGMA page_count').fetchone()[0]
        free = c.execute('PRAGMA freelist_count').fetchone()[0]
        size = c.execute('PRAGMA page_size').fetchone()[0]
        archived = 0; groups = []
        if has_table(c, 'retention_daily'):
            archived = c.execute('SELECT coalesce(sum(samples),0) FROM retention_daily').fetchone()[0]
            groups = [dict(r) for r in c.execute('SELECT * FROM retention_daily ORDER BY day DESC,host,status LIMIT 100')]
        from availability import Availability
        from browser_engine import MAX_RUNS as browser_limit
        quotas = [dict(resource='HTTPS', used=result['total'], limit=Availability.MAX_RUNS),
                  dict(resource='Browser',used=c.execute('SELECT count(*) FROM browser_runs').fetchone()[0],limit=browser_limit),
                  dict(resource='Monitores ativos',used=c.execute("SELECT count(*) FROM availability_monitors WHERE state='ACTIVE'").fetchone()[0],limit=Availability.MAX_ACTIVE)]
        daily_load = sum(1440/r[0] for r in c.execute("SELECT s.interval_minutes FROM availability_schedules s JOIN availability_monitors m ON m.host=s.host WHERE m.state='ACTIVE'"))
        days_until_cap = round(max(0, Availability.MAX_RUNS-result['total'])/daily_load,2) if daily_load else None
        return dict(days=days, plan=result, allocated_bytes=pages*size, reusable_bytes=free*size,
                    scheduled_samples_per_day=round(daily_load,1), days_until_cap=days_until_cap,
                    storage_warning=pages*size>=WARNING_BYTES, storage_warning_bytes=WARNING_BYTES,
                    archived_samples=archived, daily=groups, quotas=quotas, automatic=False)


def verify_backup(backup, key_db=None):
    """Restore to disposable private DB; prove SQLite and encrypted rows can be read.
    key_db names the original DB whose .key file must be available; never expose it.
    Does not promote a backup or change the active database.
    """
    backup = checked(Path(backup).absolute())
    with tempfile.TemporaryDirectory(prefix='dqr-restore-') as tmp:
        db = Path(tmp)/'restore.sqlite3'
        retention.backup_db(backup, db)
        with closing(retention.connection(db)) as c:
            c.row_factory = sqlite3.Row
            required = ('availability_runs','availability_monitors','auth_users','auth_sessions','notification_integrations')
            if not all(has_table(c,n) for n in required): raise ValueError('Backup não contém o esquema DQR autenticado.')
            if c.execute('PRAGMA integrity_check').fetchall()[0][0]!='ok' or c.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('Backup inválido.')
            encrypted = [dict(r) for r in c.execute('SELECT host,channel,revision,ciphertext FROM notification_integrations')]
            encrypted += [dict(host='auth:'+r['username'],channel='totp',revision=1,ciphertext=r['totp']) for r in c.execute('SELECT username,totp FROM auth_users WHERE totp IS NOT NULL')]
            if encrypted:
                if key_db is None: raise ValueError('Informe o banco original com sua chave .key para validar as credenciais.')
                key = read_key(key_db)
                fd=os.open(str(db)+'.key',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,'wb') as f: f.write(key)
                if any(unseal(db,row) is None for row in encrypted): raise ValueError('Chave incompatível ou credenciais corrompidas.')
            counts = dict(https=c.execute('SELECT count(*) FROM availability_runs').fetchone()[0],users=c.execute('SELECT count(*) FROM auth_users').fetchone()[0])
        return dict(integrity='OK',foreign_keys='OK',encrypted_records_verified=len(encrypted),counts=counts,promoted=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data-dir',type=Path,default=Path(__file__).resolve().parent/'data')
    p.add_argument('--org',default='local')
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument('--inspect',action='store_true');group.add_argument('--set-days',type=int)
    group.add_argument('--apply',action='store_true');group.add_argument('--verify-backup',type=Path)
    p.add_argument('--backup',type=Path)
    a=p.parse_args()
    if a.apply != bool(a.backup): p.error('--backup com caminho novo é obrigatório apenas para --apply.')
    os.umask(0o077)
    try:
        from server import connect
        catalog=Catalog(a.data_dir,connect)
        with exclusive(catalog.path):
            db=checked(catalog.database(catalog.get(a.org)['slug']))
            with exclusive(db):
                if a.set_days is not None:
                    set_policy(db,a.set_days);result=snapshot(db)
                elif a.apply:
                    with closing(retention.connection(db)) as c: days=policy(c)
                    result=retention.apply(db,a.backup,days)
                elif a.verify_backup: result=verify_backup(a.verify_backup,db)
                else: result=snapshot(db)
        print(json.dumps(dict(organization=a.org,**result),ensure_ascii=False,indent=2))
    except (OSError,ValueError,sqlite3.Error) as e: p.exit(1,'Manutenção não concluída: '+str(e)+'\n')


if __name__=='__main__': main()
