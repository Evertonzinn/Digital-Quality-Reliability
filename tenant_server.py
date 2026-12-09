"""Local multi-organization server. One authenticated listener, separate tenant DBs."""
import argparse
import getpass
import json
import os
import signal
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from http.server import ThreadingHTTPServer
from server import ROOT, Store, connect, AuthenticatedHandler, LabServer, Auth, Scheduler, NotificationWorker
from auth import ROLES, new_totp_secret, matching_step
from tenancy import Catalog, exclusive
import time


def provision(db, username, role, mfa):
    password=getpass.getpass('Senha (12 a 128 caracteres): ')
    if password!=getpass.getpass('Confirme a senha: '): raise ValueError('Senhas diferentes.')
    secret=None
    if mfa:
        secret=new_totp_secret(); print('Chave TOTP: '+secret)
        if matching_step(secret,getpass.getpass('Código TOTP: '),int(time.time())) is None: raise ValueError('Código TOTP inválido.')
    Auth(db,connect).create_user(username,password,role,secret)
    os.chmod(db,0o600)


def contexts(catalog, stack):
    # Legacy process-wide destinations cannot safely belong to multiple tenants.
    if any(k.startswith(('DQR_SMTP_','DQR_TELEGRAM_','DQR_WEBHOOK_')) for k in os.environ):
        raise ValueError('Remova variáveis globais de notificações; configure cada monitor na interface.')
    result={}; browser_lock=threading.Lock()
    for row in catalog.list():
        key=row['slug']; db=catalog.database(key)
        stack.enter_context(exclusive(db))
        if key!='local' and not db.is_file(): raise ValueError('Banco da organização ausente: '+key)
        auth=Auth(db,connect); os.chmod(db,0o600)
        # Never silently recreate a missing non-default tenant database.
        if key!='local':
            with connect(db) as c:
                if not c.execute('SELECT 1 FROM auth_users WHERE active=1 AND role=\'ADMIN\'').fetchone():
                    raise ValueError('Organização sem administrador ativo: '+key)
        lab=LabServer(); stack.callback(lab.server_close)
        thread=threading.Thread(target=lab.serve_forever,daemon=True); thread.start()
        stack.callback(thread.join); stack.callback(lab.shutdown)
        store=Store(db,f'http://127.0.0.1:{lab.server_port}')
        store.browser.lock=browser_lock
        result[key]=SimpleNamespace(slug=key,name=row['name'],auth=auth,store=store)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data-dir',type=Path,default=ROOT/'data'); p.add_argument('--port',type=int,default=8095)
    p.add_argument('--container-listen',action='store_true',help='Escuta interna do contêiner; use publicação apenas em loopback.')
    p.add_argument('--no-background-workers',action='store_true',help='Homologação: não inicia agendadores ou notificações automáticas.')
    group=p.add_mutually_exclusive_group(); group.add_argument('--list',action='store_true'); group.add_argument('--create-org'); group.add_argument('--create-user');
    p.add_argument('--org',default='local'); p.add_argument('--name'); p.add_argument('--admin',default='admin'); p.add_argument('--role',choices=ROLES,default='ADMIN'); p.add_argument('--mfa',action='store_true'); a=p.parse_args()
    if a.container_listen and os.environ.get('DQR_CONTAINER_STAGING')!='1': p.error('--container-listen exige DQR_CONTAINER_STAGING=1; não exponha o servidor.')
    os.umask(0o077)
    def stop_signal(signum, frame):
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        raise KeyboardInterrupt
    previous={sig:signal.signal(sig,stop_signal) for sig in (signal.SIGINT,signal.SIGTERM)}
    try:
        catalog=Catalog(a.data_dir,connect)
        if a.list:
            for row in catalog.list(): print(row['slug']+'\t'+row['name'])
            return
        if a.create_org:
            catalog.create(a.create_org,a.name,lambda db:provision(db,a.admin,'ADMIN',a.mfa)); print('Organização criada.'); return
        if a.create_user:
            with exclusive(catalog.path):
                db=catalog.database(catalog.get(a.org)['slug'])
                with exclusive(db): provision(db,a.create_user,a.role,a.mfa)
            return
        with ExitStack() as stack:
            stack.enter_context(exclusive(catalog.path))
            orgs=contexts(catalog,stack)
            with ThreadingHTTPServer(('0.0.0.0' if a.container_listen else '127.0.0.1',a.port),AuthenticatedHandler) as server:
                server.organizations=orgs
                server.background_workers=[]
                if not a.no_background_workers:
                    for org in orgs.values():
                        for worker in (Scheduler(org.store.availability),NotificationWorker(org.store.availability)):
                            worker.start(); stack.callback(worker.stop); server.background_workers.append(worker)
                print(json.dumps({'event':'dqr_started','mode':'container-staging' if a.container_listen else 'local','port':server.server_port,'background_workers':not a.no_background_workers}),flush=True)
                try: server.serve_forever()
                except KeyboardInterrupt: pass
        print(json.dumps({'event':'dqr_stopped'}),flush=True)
    except KeyboardInterrupt: pass
    except (ValueError,OSError) as exc: p.exit(1,str(exc)+'\n')
    finally:
        for sig,handler in previous.items(): signal.signal(sig,handler)

if __name__=='__main__': main()
