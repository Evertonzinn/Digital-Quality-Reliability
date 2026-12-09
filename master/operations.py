"""Narrow control-plane adapter. Read-only aggregate queries; writes offline only."""
import sqlite3
import time
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
from tenancy import checked,slug,MAX_ORGS,Catalog,exclusive
from server import connect,Store
from auth import Auth
import billing


def readonly(path):
    c=sqlite3.connect(checked(path).as_uri()+'?mode=ro',uri=True,timeout=2)
    c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');return c


def catalog_rows(root):
    root=checked(Path(root).absolute(),True)
    with closing(readonly(root/'organizations.sqlite3')) as c:
        rows=[dict(r) for r in c.execute('SELECT slug,name FROM organizations ORDER BY slug LIMIT ?', (MAX_ORGS+1,))]
    if not 1<=len(rows)<=MAX_ORGS or 'local' not in {r['slug'] for r in rows}:raise ValueError('Catálogo inválido.')
    for r in rows:slug(r['slug'])
    return rows


def tenant_db(root,key):
    root=checked(Path(root).absolute(),True);slug(key)
    return checked(root/'dqr.sqlite3' if key=='local' else checked(checked(root/'organizations',True)/key,True)/'dqr.sqlite3')


def dashboard(root):
    now=int(time.time()); rows=[]
    for org in catalog_rows(root):
        try:
            with closing(readonly(tenant_db(root,org['slug']))) as c:
                c.execute('BEGIN')
                b=billing.snapshot(c,now)
                n=lambda sql:c.execute(sql).fetchone()[0]
                row={**org,'available':True,'plan':b['contract']['plan'],'state':b['contract']['effective_state'],'stored_state':b['contract']['state'],'ends_at':b['contract']['ends_at'],'revision':b['contract']['revision'],'mrr_cents':b['contracted_mrr_cents'],'attempts':b['attempts'],'check_limit':b['contract']['check_limit'],'active_monitors':b['active_monitors'],'monitor_limit':b['contract']['monitor_limit'],'measurements':n('SELECT count(*) FROM availability_runs'),'incidents':n("SELECT count(*) FROM https_incidents WHERE state IN ('OPEN','ACK')"),'clients':n('SELECT count(*) FROM portfolio_clients WHERE archived=0')}
        except (OSError,ValueError,sqlite3.Error):row={**org,'available':False}
        rows.append(row)
    available=[r for r in rows if r['available']]; totals={k:sum(r[k] for r in available) for k in ('mrr_cents','attempts','active_monitors','measurements','incidents','clients')}
    return {'organizations':rows,'complete':len(rows)==len(available),'readable':len(available),'limit':MAX_ORGS,'totals':totals,'arr_cents':totals['mrr_cents']*12,'as_of':now,'month_utc':billing.month_key(now),'plans':[{'code':k,'price_cents':v[0],'monitor_limit':v[1],'check_limit':v[2]} for k,v in billing.PLANS.items() if k!='LOCAL']}


def create_org(root,key,name,username,password):
    catalog_rows(root) # no implicit adoption of an uninitialized catalog
    catalog=Catalog(root,connect)
    def provision(db):
        Auth(db,connect).create_user(username,password,'ADMIN')
        Store(db,'http://127.0.0.1:1') # initialization only, no probes/workers
    catalog.create(key,name,provision)


def change_contract(root,key,plan,state,end,expected_revision):
    slug(key)
    if type(expected_revision) is not int or expected_revision<1:raise ValueError('Revisão inválida.')
    if not isinstance(plan,str) or not isinstance(state,str) or not isinstance(end,str):raise ValueError('Contrato inválido.')
    if len(end)!=10:raise ValueError('Vencimento inválido.')
    expiry=int(datetime.strptime(end,'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())
    catalog_rows(root)
    catalog=Catalog(root,connect)
    with exclusive(catalog.path):
        catalog.get(key);db=tenant_db(root,key)
        with exclusive(db),connect(db) as c:
            c.execute('BEGIN IMMEDIATE')
            if billing.contract(c)['revision']!=expected_revision:raise ValueError('Contrato mudou. Atualize a tela.')
            return billing.change(c,plan,state,expiry)
