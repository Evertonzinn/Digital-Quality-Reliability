"""Local opt-in notification outbox. No network inside a measurement transaction."""
import hashlib
import hmac
import json
import logging
import os
import re
import smtplib
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

CHANNELS = ('EMAIL', 'TELEGRAM', 'WEBHOOK')
MAX_ATTEMPTS = 3
MAX_AGE = 86400
ROOT = Path(__file__).resolve().parent
if __name__ == '__main__': sys.path.insert(0,str(ROOT))
import credential_vault as vault


def configuration(env=None):
    """Only operator-owned startup settings; never accepted from HTTP requests."""
    from availability import hostname
    e = os.environ if env is None else env
    config = {}
    address = r'[A-Za-z0-9.!#$%&\x27*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}'
    try:
        host = hostname(e.get('DQR_SMTP_HOST'))
        sender, recipient = e.get('DQR_SMTP_FROM',''), e.get('DQR_SMTP_TO','')
        user, password = e.get('DQR_SMTP_USER',''), e.get('DQR_SMTP_PASSWORD','')
        port = int(e.get('DQR_SMTP_PORT','465'))
        if port in (465,587) and all(len(a)<=254 and re.fullmatch(address,a) for a in (sender,recipient)) and user and password:
            config['EMAIL'] = dict(host=host, sender=sender, recipient=recipient, user=user, password=password, port=port)
    except ValueError:
        pass
    token, chat = e.get('DQR_TELEGRAM_TOKEN',''), e.get('DQR_TELEGRAM_CHAT','')
    if re.fullmatch(r'\d{5,20}:[A-Za-z0-9_-]{20,100}',token) and re.fullmatch(r'-?\d{1,20}',chat):
        config['TELEGRAM'] = dict(token=token, chat=chat)
    try:
        url, secret = e.get('DQR_WEBHOOK_URL',''), e.get('DQR_WEBHOOK_SECRET','')
        u = urlsplit(url)
        if (len(url)<=1024 and u.scheme=='https' and u.netloc==u.hostname and not u.query and not u.fragment
                and re.fullmatch(r'/[A-Za-z0-9/._~%-]*',u.path or '/') and len(secret)>=32
                and not any(ch.isspace() for ch in url)):
            config['WEBHOOK'] = dict(host=hostname(u.hostname), path=u.path or '/', secret=secret)
    except (ValueError, TypeError):
        pass
    return config


def route_key(channel, conf):
    # Route binding (including bot identity and webhook signing secret); never returned by the API.
    keys = {'EMAIL':('host','sender','recipient','user'), 'TELEGRAM':('chat','token'), 'WEBHOOK':('host','path','secret')}[channel]
    if '_revision' in conf: return conf['_revision']
    # Preserve legacy route compatibility for the original port.
    values=[conf[k] for k in keys]
    if channel=='EMAIL' and conf.get('port',465)!=465: values.append(conf['port'])
    return hashlib.sha256(json.dumps(values,ensure_ascii=True).encode()).hexdigest()


def initialize(c):
    c.execute("""CREATE TABLE IF NOT EXISTS notification_integrations (
        host TEXT NOT NULL REFERENCES availability_monitors(host),
        channel TEXT NOT NULL CHECK(channel IN ('EMAIL','TELEGRAM','WEBHOOK')),
        revision TEXT NOT NULL UNIQUE, ciphertext BLOB NOT NULL, updated INTEGER NOT NULL,
        PRIMARY KEY(host,channel))""")
    c.execute('''CREATE TABLE IF NOT EXISTS notification_preferences (
        host TEXT NOT NULL REFERENCES availability_monitors(host),
        channel TEXT NOT NULL CHECK(channel IN ('EMAIL','TELEGRAM','WEBHOOK')),
        route TEXT NOT NULL, PRIMARY KEY(host,channel))''')
    c.execute('''CREATE TABLE IF NOT EXISTS notification_outbox (
        id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
        incident_id INTEGER REFERENCES https_incidents(id), host TEXT NOT NULL REFERENCES availability_monitors(host),
        channel TEXT NOT NULL CHECK(channel IN ('EMAIL','TELEGRAM','WEBHOOK')), route TEXT NOT NULL,
        event TEXT NOT NULL CHECK(event IN ('OPENED','RECOVERED','TEST')),
        run_id INTEGER REFERENCES availability_runs(id),
        created INTEGER NOT NULL, due INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'QUEUED' CHECK(state IN ('QUEUED','SENDING','ACCEPTED','FAILED','UNKNOWN','CANCELLED')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
        claimed INTEGER, finished INTEGER, reason TEXT,
        UNIQUE(incident_id,event,channel),
        CHECK((event='TEST' AND incident_id IS NULL AND run_id IS NULL) OR (event!='TEST' AND incident_id IS NOT NULL AND run_id IS NOT NULL)))''')
    c.execute('CREATE INDEX IF NOT EXISTS notification_due ON notification_outbox(state,due,id)')
    c.execute('''CREATE TABLE IF NOT EXISTS notification_attempts (
        job_id INTEGER NOT NULL REFERENCES notification_outbox(id), attempt INTEGER NOT NULL,
        started INTEGER NOT NULL, finished INTEGER, outcome TEXT, PRIMARY KEY(job_id,attempt))''')
    for name, operation, condition, event, run in (
        ('notification_open','INSERT',"NEW.state='OPEN'",'OPENED','confirmed_run'),
        ('notification_recovery','UPDATE OF state',"OLD.state!='RESOLVED' AND NEW.state='RESOLVED'",'RECOVERED','resolved_run')):
        c.execute(f'''CREATE TRIGGER IF NOT EXISTS {name} AFTER {operation} ON https_incidents WHEN {condition}
            BEGIN INSERT INTO notification_outbox(incident_id,host,channel,route,event,run_id,created,due)
            SELECT NEW.id,NEW.host,p.channel,p.route,'{event}',NEW.{run},CAST(strftime('%s','now') AS INTEGER),CAST(strftime('%s','now') AS INTEGER)
            FROM notification_preferences p WHERE p.host=NEW.host ON CONFLICT(incident_id,event,channel) DO NOTHING; END''')



def resolve(c, db, host, channel, legacy):
    row=c.execute('SELECT * FROM notification_integrations WHERE host=? AND channel=?',(host,channel)).fetchone()
    return vault.unseal(db,row) if row else legacy.get(channel)


def validate_fields(channel, fields):
    names={'EMAIL':{'host':'DQR_SMTP_HOST','port':'DQR_SMTP_PORT','sender':'DQR_SMTP_FROM','recipient':'DQR_SMTP_TO','user':'DQR_SMTP_USER','password':'DQR_SMTP_PASSWORD'},
           'TELEGRAM':{'token':'DQR_TELEGRAM_TOKEN','chat':'DQR_TELEGRAM_CHAT'},
           'WEBHOOK':{'url':'DQR_WEBHOOK_URL','secret':'DQR_WEBHOOK_SECRET'}}
    if channel not in CHANNELS or not isinstance(fields,dict) or set(fields)!=set(names[channel]):
        raise ValueError('Preencha todos os campos da integração.')
    if any(not isinstance(v,str) or not v or len(v)>1024 or any(ord(ch)<32 or ord(ch)==127 for ch in v) for v in fields.values()):
        raise ValueError('Campos da integração inválidos.')
    env={target:fields[name] for name,target in names[channel].items()}
    conf=configuration(env).get(channel)
    if not conf: raise ValueError('Configuração inválida. Confira os campos e a porta TLS.')
    return conf


def save_integration(av, host, channel, fields, confirmed):
    from availability import hostname
    host=hostname(host)
    if confirmed is not True: raise ValueError('Confirme a autorização do destino.')
    conf=validate_fields(channel,fields); revision=uuid.uuid4().hex; stamp=int(time.time())
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT state FROM availability_monitors WHERE host=?',(host,)).fetchone()
        if not row: raise KeyError('Monitor não encontrado')
        if row['state']=='ARCHIVED': raise ValueError('Reative o monitor antes de configurar a integração.')
        # Never silently replace a missing key if any encrypted data already exists.
        existing=c.execute('SELECT * FROM notification_integrations LIMIT 1').fetchone()
        create=existing is None
        if existing and vault.unseal(av.db,existing) is None:
            raise ValueError('Cofre indisponível. Restaure a chave original antes de alterar integrações.')
        try: encrypted=vault.seal(av.db,host,channel,revision,conf,create)
        except OSError: raise ValueError('Não foi possível acessar a chave local.') from None
        c.execute('INSERT INTO notification_integrations VALUES (?,?,?,?,?) ON CONFLICT(host,channel) DO UPDATE SET revision=excluded.revision,ciphertext=excluded.ciphertext,updated=excluded.updated',(host,channel,revision,encrypted,stamp))
        # Editing does not enable sending; require fresh authorization on every rotation.
        c.execute('DELETE FROM notification_preferences WHERE host=? AND channel=?',(host,channel))
        c.execute("UPDATE notification_outbox SET state='CANCELLED',reason='ROUTE_CHANGED',finished=? WHERE host=? AND channel=? AND state='QUEUED'",(stamp,host,channel))


def configure(av, host, channel, enabled):
    from availability import hostname
    host = hostname(host)
    if channel not in CHANNELS or type(enabled) is not bool:
        raise ValueError('Canal ou preferência inválida.')
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        conf=resolve(c,av.db,host,channel,configuration())
        if enabled and not conf: raise ValueError('Configure uma integração válida antes de ativá-la.')
        row = c.execute('SELECT state FROM availability_monitors WHERE host=?',(host,)).fetchone()
        if not row:
            raise KeyError('Monitor não encontrado')
        if enabled and row['state']!='ACTIVE':
            raise ValueError('Reative o monitor antes de habilitar notificações.')
        if enabled:
            key=route_key(channel,conf)
            c.execute('INSERT INTO notification_preferences VALUES (?,?,?) ON CONFLICT(host,channel) DO UPDATE SET route=excluded.route',(host,channel,key))
            c.execute("UPDATE notification_outbox SET state='CANCELLED',reason='ROUTE_CHANGED',finished=? WHERE host=? AND channel=? AND route!=? AND state='QUEUED'",(int(time.time()),host,channel,key))
        else:
            c.execute('DELETE FROM notification_preferences WHERE host=? AND channel=?',(host,channel))
            c.execute("UPDATE notification_outbox SET state='CANCELLED',reason='DISABLED',finished=? WHERE host=? AND channel=? AND state='QUEUED'",(int(time.time()),host,channel))


def enqueue_test(av, host, channel):
    from availability import hostname
    host=hostname(host)
    if channel not in CHANNELS:
        raise ValueError('Canal inválido.')
    stamp=int(time.time())
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        conf=resolve(c,av.db,host,channel,configuration())
        if not conf: raise ValueError('Canal não configurado.')
        key=route_key(channel,conf)
        if not c.execute("SELECT 1 FROM notification_preferences p JOIN availability_monitors m ON m.host=p.host WHERE p.host=? AND p.channel=? AND p.route=? AND m.state='ACTIVE'",(host,channel,key)).fetchone():
            raise ValueError('Habilite o canal para este monitor ativo.')
        if c.execute("SELECT 1 FROM notification_outbox WHERE host=? AND channel=? AND event='TEST' AND created>?",(host,channel,stamp-60)).fetchone():
            raise ValueError('Aguarde 60 segundos entre testes do mesmo canal e monitor.')
        if c.execute("SELECT count(*) FROM notification_outbox WHERE event='TEST' AND created>?",(stamp-3600,)).fetchone()[0]>=20:
            raise ValueError('Limite de 20 notificações de teste por hora.')
        return c.execute("INSERT INTO notification_outbox(host,channel,route,event,created,due) VALUES (?,?,?,'TEST',?,?)",(host,channel,key,stamp,stamp)).lastrowid


def snapshot(c, config=None, db=None):
    conf=configuration() if config is None else config
    integrations=[]; resolved={}
    if db is not None:
        for r in c.execute('SELECT * FROM notification_integrations ORDER BY host,channel'):
            key=(r['host'],r['channel']); resolved[key]=vault.unseal(db,r)
            integrations.append({'host':key[0],'channel':key[1],'ready':resolved[key] is not None,'updated':r['updated']})
    preferences=[]
    for p in c.execute('SELECT * FROM notification_preferences ORDER BY host,channel'):
        cfg=resolved.get((p['host'],p['channel']),conf.get(p['channel']))
        preferences.append({'host':p['host'],'channel':p['channel'],'ready':bool(cfg and p['route']==route_key(p['channel'],cfg))})
    # Only safe fields, never credentials, receiver, URL, or route hashes.
    rows=[dict(r) for r in c.execute('''SELECT id,event_key,incident_id,host,channel,event,created,due,state,attempts,finished,reason
        FROM notification_outbox ORDER BY id DESC LIMIT 100''')]
    ids=[r['id'] for r in rows]
    attempts={}
    if ids:
        for a in c.execute('SELECT * FROM notification_attempts WHERE job_id IN ('+','.join('?' for _ in ids)+') ORDER BY attempt',ids):
            attempts.setdefault(a['job_id'],[]).append(dict(a))
    for r in rows: r['history']=attempts.get(r['id'],[])
    return {'channels':{ch:ch in conf for ch in CHANNELS},'preferences':preferences,'integrations':integrations,'items':rows,
            'counts':{r[0]:r[1] for r in c.execute('SELECT state,count(*) FROM notification_outbox GROUP BY state')}}


def claim(av, config, stamp, *, with_config=False):
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        # A crashed or timed-out sender might already have transmitted the message.
        c.execute("UPDATE notification_attempts SET finished=?,outcome='UNKNOWN' WHERE finished IS NULL AND job_id IN (SELECT id FROM notification_outbox WHERE state='SENDING' AND claimed<=?)",(stamp,stamp-60))
        c.execute("UPDATE notification_outbox SET state='UNKNOWN',finished=?,reason='INTERRUPTED' WHERE state='SENDING' AND claimed<=?",(stamp,stamp-60))
        c.execute("UPDATE notification_outbox SET state='CANCELLED',finished=?,reason='EXPIRED_QUEUE' WHERE state='QUEUED' AND created<=?",(stamp,stamp-MAX_AGE))
        for row in c.execute("SELECT o.*,p.route AS current_route,m.state AS monitor_state FROM notification_outbox o LEFT JOIN notification_preferences p ON p.host=o.host AND p.channel=o.channel JOIN availability_monitors m ON m.host=o.host WHERE o.state='QUEUED' AND o.due<=? ORDER BY o.id LIMIT 100",(stamp,)).fetchall():
            channel=row['channel']; conf=resolve(c,av.db,row['host'],channel,config)
            if not conf or row['route']!=row['current_route'] or row['route']!=route_key(channel,conf) or row['monitor_state']!='ACTIVE':
                c.execute("UPDATE notification_outbox SET state='CANCELLED',finished=?,reason='ROUTE_INACTIVE' WHERE id=?",(stamp,row['id']))
                continue
            # Preserve event ordering for a monitor/channel, including backoff and claims.
            if c.execute("SELECT 1 FROM notification_outbox WHERE host=? AND channel=? AND id<? AND state IN ('QUEUED','SENDING')",(row['host'],channel,row['id'])).fetchone():
                continue
            attempt=row['attempts']+1
            c.execute("UPDATE notification_outbox SET state='SENDING',claimed=?,attempts=? WHERE id=?",(stamp,attempt,row['id']))
            c.execute('INSERT INTO notification_attempts(job_id,attempt,started) VALUES (?,?,?)',(row['id'],attempt,stamp))
            payload={'event_id':row['event_key'],'event':row['event'],'host':row['host'],'incident_id':row['incident_id'],'created':row['created']}
            if row['incident_id'] is not None:
                evidence=c.execute('SELECT i.kind,i.severity,r.status,r.http,r.duration_ms,r.created_at FROM https_incidents i JOIN availability_runs r ON r.id=? WHERE i.id=?',(row['run_id'],row['incident_id'])).fetchone()
                payload.update(dict(evidence)); payload['run_id']=row['run_id']
            job=(row['id'],attempt,channel,payload)
            if with_config:
                from locale_config import get
                conf={**conf,'_locale':get(c)}
                return (*job,conf)
            return job
    return None


def finish(av, job, outcome, stamp):
    iid, attempt, _, _=job[:4]
    if outcome not in ('ACCEPTED','RETRY','FAILED','UNKNOWN'):
        outcome='UNKNOWN'
    state='QUEUED' if outcome=='RETRY' and attempt<MAX_ATTEMPTS else 'FAILED' if outcome=='RETRY' else outcome
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("UPDATE notification_outbox SET state=?,due=?,finished=?,reason=? WHERE id=? AND state='SENDING' AND attempts=?",(state,stamp+60*2**(attempt-1),None if state=='QUEUED' else stamp,outcome,iid,attempt)).rowcount:
            c.execute('UPDATE notification_attempts SET finished=?,outcome=? WHERE job_id=? AND attempt=?',(stamp,outcome,iid,attempt))


def event_title(event,locale='pt-BR'):
    from locale_config import tr
    return tr(locale,{'OPENED':'Incidente confirmado','RECOVERED':'Recuperação confirmada','TEST':'Teste de notificação'}[event])


def message(payload,locale='pt-BR'):
    from locale_config import tr
    def t(key): return tr(locale,key)
    event=event_title(payload['event'],locale)
    return f"DQR — {event}\n{t('Monitor')}: {payload['host']}\n{t('Evento')}: {payload['event_id']}\n"+ (f"{t('Incidente')} #{payload['incident_id']} · {payload['kind']}\n{t('Medição')}: {payload['status']} · {payload['duration_ms']} ms\n{t('Data UTC')}: {payload['created_at']}\n" if payload['incident_id'] is not None else t('Teste solicitado pelo operador; não representa incidente.')+'\n')+t('Resultado observado por um monitor local, não garantia de disponibilidade global.')


def deliver(channel, payload, conf):
    from availability import public_ipv4, PinnedHTTPS
    if channel=='EMAIL':
        # Public IPv4 pinning, implicit TLS on 465; no plaintext fallback.
        host=conf['host']; ip=public_ipv4(host)
        class PinnedSMTP(smtplib.SMTP_SSL):
            def _get_socket(self, host, port, timeout):
                raw=socket.create_connection((ip,port),timeout)
                try: return self.context.wrap_socket(raw,server_hostname=host)
                except BaseException: raw.close(); raise
        mail=EmailMessage(); mail['From']=conf['sender']; mail['To']=conf['recipient']; mail['Subject']='DQR — '+event_title(payload['event'],conf.get('_locale','pt-BR')); mail['Message-ID']='<'+payload['event_id']+'@dqr.local>'; mail.set_content(message(payload,conf.get('_locale','pt-BR')))
        class PinnedStartTLS(smtplib.SMTP):
            def _get_socket(self, host, port, timeout):
                return socket.create_connection((ip,port),timeout)
        client=None
        try:
            if conf.get('port',465)==587:
                client=PinnedStartTLS(host,587,timeout=6)
                client.ehlo(); client.starttls(context=ssl.create_default_context()); client.ehlo()
            else:
                client=PinnedSMTP(host,465,timeout=6,context=ssl.create_default_context())
            client.login(conf['user'],conf['password'])
            refused=client.send_message(mail,from_addr=conf['sender'],to_addrs=[conf['recipient']])
            return 'FAILED' if refused else 'ACCEPTED'
        except smtplib.SMTPRecipientsRefused as exc:
            codes=[v[0] for v in exc.recipients.values()]; return 'RETRY' if codes and all(400<=n<500 for n in codes) else 'FAILED'
        except smtplib.SMTPResponseException as exc:
            return 'RETRY' if 400<=exc.smtp_code<500 else 'FAILED'
        finally:
            if client: client.close()
    if channel=='TELEGRAM':
        host='api.telegram.org'; path='/bot'+conf['token']+'/sendMessage'; body=json.dumps({'chat_id':conf['chat'],'text':message(payload,conf.get('_locale','pt-BR'))},ensure_ascii=False).encode(); headers={}
    else:
        host=conf['host'];path=conf['path'];body=json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()
        headers={'Idempotency-Key':payload['event_id'],'X-DQR-Signature':'sha256='+hmac.new(conf['secret'].encode(),body,hashlib.sha256).hexdigest()}
    conn=PinnedHTTPS(host,public_ipv4(host))
    try:
        conn.request('POST',path,body=body,headers={**headers,'Content-Type':'application/json','Connection':'close','User-Agent':'DQR-Notifications/0.9'})
        with conn.getresponse() as res:
            if res.status==429:
                # Conservative retry only if the requested wait fits our minimum backoff.
                after=res.getheader('Retry-After')
                return 'RETRY' if after is None or (after.isdigit() and int(after)<=60) else 'FAILED'
            if 200<=res.status<300:
                if channel=='TELEGRAM':
                    data=res.read(4097)
                    if len(data)>4096 or json.loads(data).get('ok') is not True: return 'UNKNOWN'
                return 'ACCEPTED'
            return 'FAILED' if 300<=res.status<500 else 'UNKNOWN'
    finally: conn.close()


def bounded_delivery(channel,payload,conf=None):
    try:
        result=subprocess.run([sys.executable,'-I','-B',str(ROOT/'notifications.py'),channel],input=json.dumps({'payload':payload,'config':conf}),capture_output=True,text=True,timeout=20,check=True)
        status=result.stdout.strip()
        return status if status in ('ACCEPTED','RETRY','FAILED','UNKNOWN') else 'UNKNOWN'
    except (OSError,subprocess.SubprocessError): return 'UNKNOWN'


class NotificationWorker:
    def __init__(self,av):
        self.av=av; self.stopping=threading.Event(); self.thread=threading.Thread(target=self._loop,name='dqr-notifications')
    def start(self): self.thread.start()
    def stop(self):
        self.stopping.set()
        if self.thread.is_alive(): self.thread.join()
    def tick(self):
        if self.stopping.is_set(): return False
        job=claim(self.av,configuration(),int(time.time()),with_config=True)
        if not job: return False
        outcome=bounded_delivery(job[2],job[3],job[4]); finish(self.av,job,outcome,int(time.time())); return True
    def _loop(self):
        while not self.stopping.is_set():
            try: self.tick()
            except Exception: logging.error('Falha interna no worker de notificações DQR')
            self.stopping.wait(5)


if __name__=='__main__':
    # Isolated interpreter; trusted application directory only, no user scripts.
    sys.path.insert(0,str(ROOT))
    try:
        channel=sys.argv[1]; request=json.load(sys.stdin); conf=request['config']
        print(deliver(channel,request['payload'],conf) if conf else 'FAILED')
    except Exception: print('UNKNOWN') # Never expose tokens, destinations or provider exception text.
