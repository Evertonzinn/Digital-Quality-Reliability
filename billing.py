"""Local commercial foundation; no payment processing or recognized revenue."""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

PLANS = {'LOCAL': (0, 20, None), 'START_V1': (29900, 5, 10000), 'AGENCY_V1': (59900, 20, 50000)}
STATES = ('LOCAL', 'TRIAL', 'ACTIVE', 'PAST_DUE', 'CANCELLED')


def initialize(c):
    c.execute('''CREATE TABLE IF NOT EXISTS billing_contract (
        id INTEGER PRIMARY KEY CHECK(id=1), plan TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('LOCAL','TRIAL','ACTIVE','PAST_DUE','CANCELLED')),
        price_cents INTEGER NOT NULL CHECK(price_cents>=0), monitor_limit INTEGER NOT NULL CHECK(monitor_limit BETWEEN 1 AND 20),
        check_limit INTEGER CHECK(check_limit>0), ends_at INTEGER, revision INTEGER NOT NULL CHECK(revision>=1), updated_at INTEGER NOT NULL,
        CHECK((state='LOCAL' AND plan='LOCAL' AND ends_at IS NULL AND price_cents=0 AND check_limit IS NULL)
           OR (state!='LOCAL' AND plan!='LOCAL' AND ends_at IS NOT NULL AND check_limit IS NOT NULL)))''')
    c.execute('CREATE TABLE IF NOT EXISTS billing_usage (month TEXT PRIMARY KEY, attempts INTEGER NOT NULL CHECK(attempts>=0))')
    c.execute('''CREATE TABLE IF NOT EXISTS billing_history (revision INTEGER PRIMARY KEY, plan TEXT NOT NULL,
        state TEXT NOT NULL, price_cents INTEGER NOT NULL, monitor_limit INTEGER NOT NULL,
        check_limit INTEGER, ends_at INTEGER, changed_at INTEGER NOT NULL)''')
    c.execute("INSERT OR IGNORE INTO billing_contract VALUES (1,'LOCAL','LOCAL',0,20,NULL,NULL,1,?)",(int(time.time()),))
    c.execute('''INSERT OR IGNORE INTO billing_history SELECT revision,plan,state,price_cents,monitor_limit,check_limit,ends_at,updated_at FROM billing_contract''')


def contract(c,now=None):
    row=c.execute('SELECT * FROM billing_contract WHERE id=1').fetchone()
    if row is None: raise ValueError('Contrato comercial ausente.')
    out=dict(row); now=int(time.time()) if now is None else now
    state=out['state']
    if state in ('TRIAL','ACTIVE') and now>=out['ends_at']: state='EXPIRED'
    out['effective_state']=state; out['allowed']=state in ('LOCAL','TRIAL','ACTIVE')
    return out


def month_key(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now,timezone.utc).strftime('%Y-%m')


def usage(c,now=None):
    row=c.execute('SELECT attempts FROM billing_usage WHERE month=?',(month_key(now),)).fetchone()
    return row[0] if row else 0


def check_activation(c):
    data=contract(c)
    if not data['allowed']: raise ValueError('Contrato sem autorização para novas verificações.')
    if c.execute("SELECT count(*) FROM availability_monitors WHERE state='ACTIVE'").fetchone()[0]>=data['monitor_limit']:
        raise ValueError('Limite de monitores ativos do plano atingido.')


def can_probe(c,now=None):
    data=contract(c,now)
    return data['allowed'] and (data['check_limit'] is None or usage(c,now)<data['check_limit'])


def reserve(c,now=None):
    # BEGIN IMMEDIATE required. Reserve before outbound I/O, even on interrupted attempts.
    now=int(time.time()) if now is None else now
    if not can_probe(c,now): raise ValueError('Contrato inativo ou quota mensal HTTPS atingida.')
    c.execute('INSERT INTO billing_usage VALUES (?,1) ON CONFLICT(month) DO UPDATE SET attempts=attempts+1',(month_key(now),))


def change(c,plan,state,ends_at,now=None):
    now=int(time.time()) if now is None else now
    if plan not in PLANS or state not in STATES: raise ValueError('Plano ou estado inválido.')
    if plan=='LOCAL' or state=='LOCAL': raise ValueError('LOCAL é legado; não pode ser reatribuído.')
    if type(ends_at) is not int or ends_at<=0 or (state in ('ACTIVE','TRIAL') and ends_at<=now): raise ValueError('Informe vencimento UTC futuro para contrato ativo ou trial.')
    if state=='TRIAL' and ends_at>now+14*86400: raise ValueError('Trial limitado a 14 dias.')
    previous=contract(c,now)
    if previous['plan']==plan and previous['state']==state and previous['ends_at']==ends_at: return previous['revision']
    if state=='TRIAL' and c.execute("SELECT 1 FROM billing_history WHERE state!='LOCAL'").fetchone(): raise ValueError('Trial único, sem renovação.')
    price,monitors,checks=PLANS[plan]
    if c.execute("SELECT count(*) FROM availability_monitors WHERE state='ACTIVE'").fetchone()[0]>monitors: raise ValueError('Pause os monitores excedentes antes do downgrade.')
    rev=previous['revision']+1
    c.execute('UPDATE billing_contract SET plan=?,state=?,price_cents=?,monitor_limit=?,check_limit=?,ends_at=?,revision=?,updated_at=? WHERE id=1',(plan,state,price,monitors,checks,ends_at,rev,now))
    c.execute('INSERT INTO billing_history VALUES (?,?,?,?,?,?,?,?)',(rev,plan,state,price,monitors,checks,ends_at,now))
    return rev


def snapshot(c,now=None):
    now=int(time.time()) if now is None else now
    data=contract(c,now); mrr=data['price_cents'] if data['effective_state']=='ACTIVE' else 0
    return {'contract':data,'currency':'BRL','month_utc':month_key(now),'attempts':usage(c,now),
            'active_monitors':c.execute("SELECT count(*) FROM availability_monitors WHERE state='ACTIVE'").fetchone()[0],
            'contracted_mrr_cents':mrr,'contracted_arr_cents':mrr*12,
            'catalog':[{'code':k,'price_cents':v[0],'monitor_limit':v[1],'check_limit':v[2]} for k,v in PLANS.items() if k!='LOCAL'],
            'history':[dict(r) for r in c.execute('SELECT * FROM billing_history ORDER BY revision DESC LIMIT 50')]}


def main():
    from server import ROOT,connect
    from tenancy import Catalog,exclusive
    import sqlite3
    p=argparse.ArgumentParser(description='Billing local; alteração apenas pelo operador Linux com servidor parado.')
    p.add_argument('--data-dir',type=Path,default=ROOT/'data');p.add_argument('--org',default='local');p.add_argument('--summary',action='store_true')
    p.add_argument('--plan',choices=tuple(k for k in PLANS if k!='LOCAL'));p.add_argument('--state',choices=STATES[1:]);p.add_argument('--ends',help='Data UTC exclusiva YYYY-MM-DD');a=p.parse_args()
    if any((a.plan,a.state,a.ends)) and (not all((a.plan,a.state,a.ends)) or a.summary):p.error('Use --plan, --state e --ends juntos, sem --summary.')
    try:
        catalog=Catalog(a.data_dir,connect)
        with exclusive(catalog.path):
            rows=catalog.list() if a.summary else [catalog.get(a.org)];result=[];now=int(time.time())
            for org in rows:
                db=catalog.database(org['slug'])
                if not db.is_file():raise ValueError('Banco inexistente; inicialize a organização primeiro.')
                with exclusive(db),connect(db) as c:
                    c.execute('BEGIN IMMEDIATE')
                    if a.plan:
                        end=int(datetime.strptime(a.ends,'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp())
                        change(c,a.plan,a.state,end,now)
                    result.append({'organization':org['slug'],**snapshot(c,now)})
            if a.summary:
                mrr=sum(r['contracted_mrr_cents'] for r in result)
                print(json.dumps({'organizations':result,'contracted_mrr_cents':mrr,'contracted_arr_cents':12*mrr,'currency':'BRL'},ensure_ascii=False,indent=2))
            else: print(json.dumps(result[0],ensure_ascii=False,indent=2))
    except (ValueError,OSError,sqlite3.Error) as e:p.exit(1,'Billing não concluído: '+str(e)+'\n')

if __name__=='__main__': main()
