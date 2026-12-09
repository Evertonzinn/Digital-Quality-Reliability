"""Local multi-organization server. One authenticated listener, separate tenant DBs."""
import argparse
import getpass
import json
import logging
import os
import signal
import sqlite3
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from http.server import ThreadingHTTPServer
from server import ROOT, Store, connect, AuthenticatedHandler, LabServer, Auth, Scheduler, NotificationWorker
from auth import ROLES, new_totp_secret, matching_step
from tenancy import Catalog, exclusive, shared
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


def check_environment():
    # Legacy process-wide destinations cannot safely belong to multiple tenants.
    if any(k.startswith(('DQR_SMTP_','DQR_TELEGRAM_','DQR_WEBHOOK_')) for k in os.environ):
        raise ValueError('Remova variáveis globais de notificações; configure cada monitor na interface.')


def context_for(catalog, row, stack, browser_lock, *, online=False):
    key=row['slug']; db=catalog.database(key)
    stack.enter_context((shared if online else exclusive)(db))
    if key!='local' and not db.is_file(): raise ValueError('Banco da organização ausente: '+key)
    auth=Auth(db,connect); os.chmod(db,0o600)
    if key!='local':
        with connect(db) as c:
            if not c.execute("SELECT 1 FROM auth_users WHERE active=1 AND role='ADMIN'").fetchone():
                raise ValueError('Organização sem administrador ativo: '+key)
    lab=LabServer(); stack.callback(lab.server_close)
    thread=threading.Thread(target=lab.serve_forever,daemon=True); thread.start()
    stack.callback(thread.join); stack.callback(lab.shutdown)
    store=Store(db,f'http://127.0.0.1:{lab.server_port}')
    store.browser.lock=browser_lock
    return SimpleNamespace(slug=key,name=row['name'],auth=auth,store=store)


def contexts(catalog, stack):
    """Offline/test bootstrap with exclusive per-database locks."""
    check_environment()
    browser_lock=threading.Lock()
    return {row['slug']:context_for(catalog,row,stack,browser_lock) for row in catalog.list()}


class RuntimeOrganizations:
    """Append-only live registry. Publish context only after fully initialized.

    The caller holds a shared catalog lock and a separate exclusive runtime lock.
    Only this thread adds contexts; no dynamic unload, deletion or worker restart.
    """
    def __init__(self,catalog,background=True,interval=2):
        check_environment()
        self.catalog=catalog; self.background=background; self.interval=interval
        self.browser_lock=threading.Lock(); self.stopping=threading.Event()
        self.lock=threading.Lock(); self.items={}; self.workers=[]; self.resources=ExitStack()
        self.healthy=False
        self.thread=threading.Thread(target=self._loop,name='dqr-organizations')

    def get(self,key):
        with self.lock: return self.items.get(key)

    def values(self):
        with self.lock: return tuple(self.items.values())

    def ready(self):
        try: expected={r['slug'] for r in self.catalog.list()}
        except (ValueError,OSError,sqlite3.Error): return False
        with self.lock:
            return self.healthy and expected==set(self.items) and self.thread.is_alive() and all(w.thread.is_alive() for w in self.workers)

    def refresh(self):
        rows=self.catalog.list()
        with self.lock:
            if not set(self.items).issubset({r['slug'] for r in rows}):
                raise ValueError('Remoção de organização em execução não suportada.')
        for row in rows:
            if self.stopping.is_set(): return
            if self.get(row['slug']) is not None: continue
            with ExitStack() as pending:
                org=context_for(self.catalog,row,pending,self.browser_lock,online=True)
                workers=[]
                if self.background:
                    for worker in (Scheduler(org.store.availability),NotificationWorker(org.store.availability)):
                        worker.start(); pending.callback(worker.stop); workers.append(worker)
                self.resources.callback(pending.pop_all().close)
                with self.lock:
                    self.items[row['slug']]=org; self.workers.extend(workers)
        with self.lock: self.healthy=True

    def _loop(self):
        while not self.stopping.wait(self.interval):
            try: self.refresh()
            except Exception:
                with self.lock: self.healthy=False
                logging.exception('Falha na atualização do catálogo DQR')

    def start(self):
        try:
            self.refresh(); self.thread.start()
        except BaseException:
            self.resources.close(); raise

    def stop(self):
        self.stopping.set()
        if self.thread.is_alive(): self.thread.join()
        self.resources.close()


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
            stack.enter_context(exclusive(catalog.path.with_name("workspace-runtime.sqlite3")))
            stack.enter_context(shared(catalog.path))
            orgs=RuntimeOrganizations(catalog,background=not a.no_background_workers)
            orgs.start(); stack.callback(orgs.stop)
            with ThreadingHTTPServer(('0.0.0.0' if a.container_listen else '127.0.0.1',a.port),AuthenticatedHandler) as server:
                server.organizations=orgs
                print(json.dumps({'event':'dqr_started','mode':'container-staging' if a.container_listen else 'local','port':server.server_port,'background_workers':not a.no_background_workers}),flush=True)
                try: server.serve_forever()
                except KeyboardInterrupt: pass
        print(json.dumps({'event':'dqr_stopped'}),flush=True)
    except KeyboardInterrupt: pass
    except (ValueError,OSError) as exc: p.exit(1,str(exc)+'\n')
    finally:
        for sig,handler in previous.items(): signal.signal(sig,handler)

if __name__=='__main__': main()
