"""Offline full-workspace backup and verification; no automatic restore/promotion."""
import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
from credential_vault import read_key
from maintenance import verify_backup
from retention import backup_db
from tenancy import checked, exclusive, slug, MAX_ORGS


def file_hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def layout(root):
    root=checked(Path(root).absolute(), True)
    catalog=checked(root/'organizations.sqlite3')
    with closing(sqlite3.connect(catalog.as_uri()+'?mode=ro',uri=True)) as c:
        rows=c.execute('SELECT slug FROM organizations ORDER BY slug').fetchall()
    keys=[slug(row[0]) for row in rows]
    if 'local' not in keys or len(keys)>MAX_ORGS: raise ValueError('Catálogo inválido.')
    paths=[]
    for key in keys:
        if key=='local': db=root/'dqr.sqlite3'
        else: db=checked(checked(root/'organizations',True)/key,True)/'dqr.sqlite3'
        paths.append(checked(db))
    return catalog,paths


def create(source,destination):
    source=Path(source).absolute(); dest=Path(destination).absolute()
    if source.resolve()==dest.resolve() or source.resolve() in dest.resolve().parents:
        raise ValueError('Backup deve ficar fora da pasta ativa.')
    with ExitStack() as stack:
        checked(source,True)
        stack.enter_context(exclusive(checked(source/'organizations.sqlite3')))
        catalog,dbs=layout(source)
        for db in dbs: stack.enter_context(exclusive(db))
        dest.mkdir(mode=0o700,parents=False,exist_ok=False)
        # On failure retain incomplete directory for inspection, never overwrite.
        files={}
        for src in [catalog,*dbs]:
            rel=src.relative_to(source); target=dest/rel
            target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            backup_db(src,target); files[str(rel)]=file_hash(target)
            if src==catalog: continue
            key=Path(str(src)+'.key')
            if key.exists() or key.is_symlink():
                checked(key); raw=read_key(src)
                kp=Path(str(target)+'.key')
                with os.fdopen(os.open(kp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),'wb') as f:
                    f.write(raw); f.flush(); os.fsync(f.fileno())
                files[str(kp.relative_to(dest))]=file_hash(kp)
            verify_backup(target,target)
        manifest=dest/'manifest.json'
        with os.fdopen(os.open(manifest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),'w') as f:
            json.dump({'version':1,'files':files},f,indent=2);f.flush();os.fsync(f.fileno())
        return {'status':'VERIFIED','databases':len(dbs),'files':len(files)}


def verify(directory):
    root=checked(Path(directory).absolute(),True)
    if stat.S_IMODE(root.stat().st_mode)!=0o700: raise ValueError('Diretório de backup deve ter permissão 0700.')
    manifest=checked(root/'manifest.json')
    if manifest.stat().st_size>16384: raise ValueError('Manifesto inválido.')
    data=json.loads(manifest.read_text()); catalog,dbs=layout(root)
    paths=[catalog,*dbs]
    for db in dbs:
        key=Path(str(db)+'.key')
        if key.exists() or key.is_symlink(): checked(key);read_key(db);paths.append(key)
    if data.get('version')!=1 or set(data.get('files',{}))!={str(p.relative_to(root)) for p in paths}: raise ValueError('Manifesto divergente.')
    for p in paths:
        if stat.S_IMODE(p.stat().st_mode)!=0o600 or file_hash(p)!=data['files'][str(p.relative_to(root))]: raise ValueError('Arquivo alterado ou permissão insegura.')
    for p in [catalog,*dbs]:
        with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as c:
            if c.execute('PRAGMA integrity_check').fetchall()!=[('ok',)] or c.execute('PRAGMA foreign_key_check').fetchone(): raise ValueError('Banco corrompido.')
    for db in dbs: verify_backup(db,db)
    return {'status':'VERIFIED','databases':len(dbs),'files':len(paths)}


def restore(directory,destination):
    """Restore only to a new private directory; never promote or start workers."""
    root=Path(directory).absolute(); dest=Path(destination).absolute()
    if root.resolve()==dest.resolve() or root.resolve() in dest.resolve().parents:
        raise ValueError('Restauração deve ficar fora do backup.')
    verify(root)
    catalog,dbs=layout(root)
    dest.mkdir(mode=0o700,parents=False,exist_ok=False)
    for src in [catalog,*dbs]:
        target=dest/src.relative_to(root)
        target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        backup_db(src,target)
        if src==catalog: continue
        key=Path(str(src)+'.key')
        if key.exists():
            raw=read_key(src)
            with os.fdopen(os.open(str(target)+'.key',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),'wb') as f:
                f.write(raw); f.flush(); os.fsync(f.fileno())
        with closing(sqlite3.connect(target)) as c,c:
            c.execute('DELETE FROM auth_sessions')
        verify_backup(target,target)
    return {'status':'RESTORED','databases':len(dbs),'promoted':False,'start_workers':False}


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='action',required=True)
    b=sub.add_parser('create');b.add_argument('source');b.add_argument('destination')
    v=sub.add_parser('verify');v.add_argument('directory')
    r=sub.add_parser('restore');r.add_argument('directory');r.add_argument('destination');a=p.parse_args();os.umask(0o077)
    try: print(json.dumps(create(a.source,a.destination) if a.action=='create' else restore(a.directory,a.destination) if a.action=='restore' else verify(a.directory)))
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as e: p.exit(1,'Backup não concluído: '+str(e)+'\n')

if __name__=='__main__': main()
