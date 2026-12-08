"""Offline HTTPS retention maintenance. Dry run by default; never runs on startup."""
import argparse
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Keep latest measurement for each host, plus all rows referenced by incidents,
# streaks, and notifications. Only the transport evidence of pruned rows is removed.
CANDIDATES='''SELECT r.id FROM availability_runs r WHERE r.created_at < ?
 AND r.id != (SELECT max(x.id) FROM availability_runs x WHERE x.host=r.host)
 AND NOT EXISTS (SELECT 1 FROM https_incidents i WHERE r.id IN (i.first_run,i.confirmed_run,i.last_run,i.recovery_run,i.resolved_run))
 AND NOT EXISTS (SELECT 1 FROM https_streaks s WHERE r.id IN (s.first_run,s.last_run))
 AND NOT EXISTS (SELECT 1 FROM notification_outbox n WHERE n.run_id=r.id)'''


def connection(path):
    c=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=rw',uri=True,timeout=5)
    c.execute('PRAGMA foreign_keys=ON')
    return c


def cutoff(days,now=None):
    if type(days) is not int or not 30<=days<=3650: raise ValueError('Retenção entre 30 e 3650 dias.')
    return ((now or datetime.now(timezone.utc))-timedelta(days=days)).isoformat(timespec='seconds')


def plan(c,limit):
    total=c.execute('SELECT count(*) FROM availability_runs').fetchone()[0]
    old=c.execute('SELECT count(*) FROM availability_runs WHERE created_at < ?',(limit,)).fetchone()[0]
    eligible=c.execute('SELECT count(*) FROM ('+CANDIDATES+')',(limit,)).fetchone()[0]
    return {'cutoff':limit,'total':total,'older_than_cutoff':old,'eligible':eligible,'protected_old':old-eligible}


def inspect(db,days=90,now=None):
    c=connection(db)
    try:
        c.execute('BEGIN')
        return plan(c,cutoff(days,now))
    finally:c.close()


def backup_db(db,destination):
    dest=Path(destination).resolve()
    if dest==Path(db).resolve(): raise ValueError('Backup deve ser diferente do banco.')
    # O_EXCL avoids overwrite, symlink races and accidentally replacing an existing backup.
    fd=os.open(dest,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)
    src=out=None
    try:
        src=connection(db);out=connection(dest);src.backup(out)
        if out.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or out.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Backup não passou pela verificação de integridade.')
    finally:
        if out:out.close()
        if src:src.close()
    return str(dest)


def apply(db,backup,days=90,now=None):
    c=connection(db)
    try:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('PRAGMA foreign_key_check').fetchone(): raise ValueError('Banco possui referências inválidas; manutenção bloqueada.')
        result=plan(c,cutoff(days,now))
        if not result['eligible']:return {**result,'deleted':0,'backup':None}
        path=backup_db(db,backup)
        c.execute('CREATE TEMP TABLE prune_ids(id INTEGER PRIMARY KEY)')
        c.execute('INSERT INTO prune_ids '+CANDIDATES,(result['cutoff'],))
        c.execute('DELETE FROM availability_transport WHERE run_id IN (SELECT id FROM prune_ids)')
        count=c.execute('DELETE FROM availability_runs WHERE id IN (SELECT id FROM prune_ids)').rowcount
        if count!=result['eligible'] or c.execute('PRAGMA foreign_key_check').fetchone(): raise ValueError('Inconsistência de retenção; alterações revertidas.')
        c.commit()
        return {**result,'deleted':count,'backup':path}
    finally:c.close()


def main():
    p=argparse.ArgumentParser(description='Manutenção OFFLINE: encerre o servidor DQR antes de usar.')
    p.add_argument('--db',type=Path,default=Path(__file__).resolve().parent/'data'/'dqr.sqlite3')
    p.add_argument('--days',type=int,default=90);p.add_argument('--apply',action='store_true');p.add_argument('--backup',type=Path)
    a=p.parse_args()
    if a.apply and not a.backup:p.error('--apply exige --backup com novo caminho; preserve a chave .key separadamente.')
    if not a.apply and a.backup:p.error('--backup somente com --apply')
    try:print(json.dumps(apply(a.db,a.backup,a.days) if a.apply else inspect(a.db,a.days),ensure_ascii=False,indent=2))
    except (ValueError,OSError,sqlite3.Error) as e:p.exit(1,'Manutenção não concluída: '+str(e)+'\n')


if __name__=='__main__':main()
