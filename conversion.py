"""Local, opt-in conversion evidence; no automatic submission or public receiver."""
import hashlib
import hmac
import re
import secrets
import time
from availability import hostname, monitor_name

MAX_CHECKS=200
MAX_PER_HOST=10
MAX_CHALLENGES=1000
TTL=900
TOKEN_RE=re.compile(r'[A-Za-z0-9_-]{43}')
EVENT_RE=re.compile(r'[A-Za-z0-9_.:-]{1,80}')
# A deliberately small CSS subset: tag, id, class, attribute presence and descendants.
TAG=r'[a-zA-Z][a-zA-Z0-9-]*'
QUAL=r'(?:[.#][a-zA-Z_][a-zA-Z0-9_-]*|\[[a-zA-Z_][a-zA-Z0-9_-]*\])'
SIMPLE=rf'(?:{TAG}{QUAL}*|{QUAL}+)'
SELECTOR=re.compile(rf'{SIMPLE}(?: {SIMPLE})*')


def initialize(c):
    c.execute('''CREATE TABLE IF NOT EXISTS conversion_checks (
        id INTEGER PRIMARY KEY, host TEXT NOT NULL REFERENCES availability_monitors(host),
        name TEXT NOT NULL, selector TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
        created_at INTEGER NOT NULL)''')
    c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS conversion_active_selector ON conversion_checks(host,selector) WHERE active=1''')
    c.execute('''CREATE TABLE IF NOT EXISTS conversion_challenges (
        id TEXT PRIMARY KEY, host TEXT NOT NULL REFERENCES availability_monitors(host),
        name TEXT NOT NULL, token_hash TEXT NOT NULL, created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1)))''')
    c.execute('''CREATE TABLE IF NOT EXISTS conversion_receipts (
        challenge_id TEXT NOT NULL REFERENCES conversion_challenges(id), event_id TEXT NOT NULL,
        received_at INTEGER NOT NULL, PRIMARY KEY(challenge_id,event_id))''')


def active_monitor(c,host):
    if not c.execute("SELECT 1 FROM availability_monitors WHERE host=? AND state='ACTIVE' AND authorized_at IS NOT NULL",(host,)).fetchone():
        raise ValueError('Monitor não autorizado ou inativo.')


def add_check(av,host,name,selector,confirmed):
    host,name=hostname(host),monitor_name(name)
    if confirmed is not True: raise ValueError('Confirme a autorização do teste de leitura.')
    if not isinstance(selector,str) or not 1<=len(selector)<=120 or not SELECTOR.fullmatch(selector):
        raise ValueError('Use seletor CSS simples, como form#contato ou button.enviar. Sem funções, valores ou scripts.')
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE'); active_monitor(c,host)
        if c.execute('SELECT count(*) FROM conversion_checks').fetchone()[0]>=MAX_CHECKS: raise ValueError('Limite de verificações cadastradas.')
        if c.execute('SELECT count(*) FROM conversion_checks WHERE host=? AND active=1',(host,)).fetchone()[0]>=MAX_PER_HOST: raise ValueError('Limite de 10 verificações ativas por monitor.')
        if c.execute('SELECT 1 FROM conversion_checks WHERE host=? AND selector=? AND active=1',(host,selector)).fetchone(): raise ValueError('Seletor já cadastrado.')
        return c.execute('INSERT INTO conversion_checks(host,name,selector,created_at) VALUES (?,?,?,?)',(host,name,selector,int(time.time()))).lastrowid


def archive_check(av,iid):
    if type(iid) is not int or iid<1: raise ValueError('Verificação inválida.')
    with av.connect(av.db) as c:
        if not c.execute('UPDATE conversion_checks SET active=0 WHERE id=? AND active=1',(iid,)).rowcount: raise KeyError('Verificação não encontrada.')


def checks_for(c,host):
    return [dict(r) for r in c.execute('SELECT id,name,selector FROM conversion_checks WHERE host=? AND active=1 ORDER BY id',(host,))]


def normalize_checks(raw,checks,complete):
    # Trust the configured list, never arbitrary IDs or selectors from the worker.
    byid={}
    if isinstance(raw,list) and len(raw)<=MAX_PER_HOST:
        for r in raw:
            if not isinstance(r,dict) or type(r.get('id')) is not int: continue
            i=r['id']
            if i in byid: byid[i]=None; continue
            count=r.get('count'); byid[i]=count if type(count) is int and 0<=count<=100000 else None
    return [{**r,'count':byid.get(r['id']), 'state':('PRESENT' if byid[r['id']]>0 else 'ABSENT') if complete and byid.get(r['id']) is not None else 'INCONCLUSIVE'} for r in checks]


def new_challenge(av,host,name,confirmed,now=None):
    host,name=hostname(host),monitor_name(name)
    if confirmed is not True: raise ValueError('Confirme que o destino de teste é autorizado e não gera lead comercial.')
    now=int(time.time()) if now is None else now
    token=secrets.token_urlsafe(32); cid=secrets.token_hex(16)
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE'); active_monitor(c,host)
        if c.execute('SELECT count(*) FROM conversion_challenges').fetchone()[0]>=MAX_CHALLENGES: raise ValueError('Limite de desafios atingido.')
        if c.execute('SELECT 1 FROM conversion_challenges WHERE host=? AND cancelled=0 AND expires_at>?',(host,now)).fetchone(): raise ValueError('Já existe um desafio em janela de observação para este monitor.')
        c.execute('INSERT INTO conversion_challenges(id,host,name,token_hash,created_at,expires_at) VALUES (?,?,?,?,?,?)',(cid,host,name,hashlib.sha256(token.encode()).hexdigest(),now,now+TTL))
    return {'id':cid,'token':token,'expires_at':now+TTL,'host':host}


def receipt(av,cid,token,event_id,now=None):
    now=int(time.time()) if now is None else now
    if not isinstance(cid,str) or not re.fullmatch('[0-9a-f]{32}',cid) or not isinstance(token,str) or not TOKEN_RE.fullmatch(token) or not isinstance(event_id,str) or not EVENT_RE.fullmatch(event_id): raise ValueError('Recibo inválido.')
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM conversion_challenges WHERE id=?',(cid,)).fetchone()
        digest=hashlib.sha256(token.encode()).hexdigest()
        if not row or not hmac.compare_digest(row['token_hash'],digest): raise ValueError('Desafio ou credencial inválida.')
        active_monitor(c,row['host'])
        if row['cancelled'] or now>=row['expires_at'] or now<row['created_at']: raise ValueError('Desafio indisponível ou expirado.')
        if c.execute('SELECT 1 FROM conversion_receipts WHERE challenge_id=? AND event_id=?',(cid,event_id)).fetchone(): return {'accepted':True,'replay':True}
        if c.execute('SELECT count(*) FROM conversion_receipts WHERE challenge_id=?',(cid,)).fetchone()[0]>=20: raise ValueError('Limite de recibos do desafio atingido.')
        c.execute('INSERT INTO conversion_receipts VALUES (?,?,?)',(cid,event_id,now))
        return {'accepted':True,'replay':False}


def cancel_host(c,host):
    c.execute('UPDATE conversion_challenges SET cancelled=1 WHERE host=? AND cancelled=0 AND expires_at>?',(host,int(time.time())))


def snapshot(c,now=None):
    now=int(time.time()) if now is None else now
    checks=[dict(r) for r in c.execute('SELECT * FROM conversion_checks ORDER BY id DESC')]
    rows=[dict(r) for r in c.execute('''SELECT d.id,d.host,d.name,d.created_at,d.expires_at,d.cancelled,count(r.event_id) AS receipt_count,min(r.received_at) AS first_receipt_at FROM conversion_challenges d LEFT JOIN conversion_receipts r ON r.challenge_id=d.id GROUP BY d.id ORDER BY d.created_at DESC,d.id LIMIT 100''')]
    for r in rows:
        count=r['receipt_count']
        r['state']='CANCELLED' if r['cancelled'] else 'DUPLICATE' if count>1 else 'RECEIPT_OBSERVED' if count==1 else 'NOT_OBSERVED' if now>=r['expires_at'] else 'WAITING'
    return {'checks':checks,'challenges':rows,'ttl_seconds':TTL}
