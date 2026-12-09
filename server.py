"""DQR local showcase. Synthetic conversion lab and opt-in public HTTPS monitors."""
import argparse, json, sqlite3, threading, time, uuid, re, signal, os, fcntl, getpass
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, parse_qs
from lab.lab import LabServer, MODES
from availability import Availability
from scheduler import Scheduler
from notifications import NotificationWorker, configure as configure_notification, enqueue_test, save_integration
from history import history
from transport import transport_history
from performance import performance_history
from reports import report_data, pdf_report
from browser_engine import BrowserEngine
import conversion
import portfolio
import locale_config
from auth import Auth, ROLES, new_totp_secret, matching_step
from secure_http import secured

ROOT = Path(__file__).resolve().parent
LABELS = {'healthy':'Entrega correta','silent_drop':'Descarte silencioso','wrong_id':'Identificador divergente','form_rejected':'Formulário rejeitado','destination_unavailable':'Destino indisponível','duplicate':'Entrega duplicada'}
FAIL = {'DELIVERY_NOT_OBSERVED','SUBMISSION_REJECTED','DUPLICATE_DELIVERY'}

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
@contextmanager
def connect(path):
    c=sqlite3.connect(path,timeout=5); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON')
    try:
        with c: yield c
    finally: c.close()

def trace_probe(base, mode):
    if mode not in MODES: raise ValueError('Cenário inválido')
    # base is created exclusively by our LabServer; never comes from the API.
    u=urlsplit(base)
    if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port: raise ValueError('Destino não permitido')
    token='DQR-LAB-'+uuid.uuid4().hex; steps=[]; started=time.monotonic(); count=None
    opener=build_opener(ProxyHandler({}))
    def request(name,path,data=None):
        t=time.monotonic(); req=Request(base+path,data=data)
        try:
            with opener.open(req,timeout=2) as r: code=r.status; body=r.read(65536)
        except HTTPError as e: code=e.code; body=e.read(65536)
        except (OSError,URLError): code=None; body=b''
        steps.append({'name':name,'http':code,'ms':round((time.monotonic()-t)*1000),'state':'PASS' if code==200 else 'UNKNOWN' if code is None else 'FAIL'})
        return code,body
    code,body=request('Página e formulário','/?mode='+mode)
    status='INCONCLUSIVE'
    if code==200 and b'<form' in body:
        code,body=request('Submissão HTTP','/submit?mode='+mode,urlencode({'test_id':token}).encode())
        if code==422: status='SUBMISSION_REJECTED'
        elif code==200 and b'Envio confirmado' in body:
            code,body=request('Confirmação do destino','/receipts?'+urlencode({'mode':mode,'test_id':token}))
            if code==200:
                try:
                    ids=json.loads(body)['ids']; count=ids.count(token)
                    status='DELIVERED' if count==1 else 'DUPLICATE_DELIVERY' if count>1 else 'DELIVERY_NOT_OBSERVED'
                    steps[-1]['state']='PASS' if count==1 else 'FAIL'; steps[-1]['detail']=f'{count} recibo(s) com o identificador exato'
                except (ValueError,KeyError,AttributeError,TypeError): steps[-1]['state']='UNKNOWN'
            else: steps[-1]['state']='UNKNOWN'
        elif code==200: steps[-1]['state']='UNKNOWN'
    elif code==200: steps[-1]['state']='UNKNOWN'
    return {'id':str(uuid.uuid4()),'token':token,'status':status,'receipt_count':count,'steps':steps,'duration_ms':round((time.monotonic()-started)*1000),'created_at':now(),'mode':mode}

class Store:
    def __init__(self,path,base,hosts=()):
        self.availability=Availability(path,connect,hosts)
        self.browser=BrowserEngine(self.availability)
        with connect(path) as c:
            portfolio.initialize(c); locale_config.initialize(c)
        self.path=path; self.base=base; self.lock=threading.RLock()
        with connect(path) as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS journeys(id INTEGER PRIMARY KEY, name TEXT NOT NULL, client TEXT NOT NULL, mode TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, journey_id INTEGER NOT NULL REFERENCES journeys(id), created_at TEXT NOT NULL, status TEXT NOT NULL, evidence TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY, journey_id INTEGER NOT NULL REFERENCES journeys(id), first_run TEXT NOT NULL REFERENCES runs(id), last_run TEXT NOT NULL REFERENCES runs(id), status TEXT NOT NULL CHECK(status IN ('OPEN','ACK','RESOLVED')), kind TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS one_active ON incidents(journey_id) WHERE status IN ('OPEN','ACK');''')
    def seed(self):
        with self.lock, connect(self.path) as c:
            if c.execute('SELECT COUNT(*) FROM journeys').fetchone()[0]: return
            for name,client,mode in [('Captação de orçamento','Studio Aurora','healthy'),('Contato comercial','Norte Digital','silent_drop'),('Solicitação de proposta','Atlas B2B','duplicate'),('Agendamento de demo','Vértice Labs','destination_unavailable'),('Formulário de campanha','Lumina','healthy')]:
                c.execute('INSERT INTO journeys(name,client,mode,created_at) VALUES (?,?,?,?)',(name,client,mode,now()))
        for j in self.snapshot()['journeys']: self.run(j['id'])
    def snapshot(self):
        with self.lock, connect(self.path) as c:
            journeys=[dict(x) for x in c.execute('SELECT * FROM journeys ORDER BY id')]
            runs=[dict(x) for x in c.execute('SELECT * FROM runs ORDER BY rowid DESC LIMIT 500')]
            for r in runs: r.update(json.loads(r.pop('evidence')))
            incidents=[dict(x) for x in c.execute('SELECT * FROM incidents ORDER BY id DESC')]
            for j in journeys:
                r=c.execute('SELECT evidence FROM runs WHERE journey_id=? ORDER BY rowid DESC LIMIT 1',(j['id'],)).fetchone(); j['latest']=json.loads(r[0]) if r else None
            return {'journeys':journeys,'runs':runs,'incidents':incidents,'environment':'LAB_HTTP','modes':LABELS}
    def create(self,name,client,mode):
        if not isinstance(name,str) or not isinstance(client,str) or not 1<=len(name.strip())<=80 or not 1<=len(client.strip())<=80 or mode not in MODES: raise ValueError('Preencha nome, cliente e cenário válidos.')
        with self.lock,connect(self.path) as c:
            if c.execute('SELECT COUNT(*) FROM journeys').fetchone()[0]>=100: raise ValueError('Limite de 100 jornadas do laboratório.')
            return c.execute('INSERT INTO journeys(name,client,mode,created_at) VALUES (?,?,?,?)',(name.strip(),client.strip(),mode,now())).lastrowid
    def mode(self,jid,mode):
        if mode not in MODES: raise ValueError('Cenário inválido')
        with self.lock,connect(self.path) as c:
            if not c.execute('UPDATE journeys SET mode=? WHERE id=?',(mode,jid)).rowcount: raise KeyError('Jornada não encontrada')
    def run(self,jid):
        with self.lock,connect(self.path) as c:
            j=c.execute('SELECT * FROM journeys WHERE id=?',(jid,)).fetchone()
            if not j: raise KeyError('Jornada não encontrada')
            if c.execute('SELECT COUNT(*) FROM runs').fetchone()[0]>=10000: raise ValueError('Limite de execuções do laboratório atingido.')
            r=trace_probe(self.base,j['mode']); r['journey_id']=jid
            c.execute('INSERT INTO runs VALUES (?,?,?,?,?)',(r['id'],jid,r['created_at'],r['status'],json.dumps(r)))
            active=c.execute("SELECT id FROM incidents WHERE journey_id=? AND status IN ('OPEN','ACK')",(jid,)).fetchone()
            if r['status'] in FAIL or r['status']=='INCONCLUSIVE':
                if active: c.execute('UPDATE incidents SET last_run=?,kind=?,updated_at=? WHERE id=?',(r['id'],r['status'],now(),active['id']))
                else: c.execute('INSERT INTO incidents(journey_id,first_run,last_run,status,kind,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',(jid,r['id'],r['id'],'OPEN',r['status'],now(),now()))
            elif r['status']=='DELIVERED' and active: c.execute("UPDATE incidents SET last_run=?,status='RESOLVED',updated_at=? WHERE id=?",(r['id'],now(),active['id']))
            return r
    def ack(self,iid):
        with self.lock,connect(self.path) as c:
            if not c.execute("UPDATE incidents SET status='ACK',updated_at=? WHERE id=? AND status='OPEN'",(now(),iid)).rowcount: raise ValueError('Incidente não está aberto.')

class Handler(BaseHTTPRequestHandler):
    @property
    def store(self): return getattr(self, "context", self.server).store
    def log_message(self,*args): pass
    def valid_host(self): return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}')
    def reply(self,status,data,ctype='application/json; charset=utf-8',attachment=None):
        body=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"); 
        if attachment: self.send_header('Content-Disposition', 'attachment; filename="'+attachment+'"')
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if not self.valid_host(): return self.reply(403,{'error':'Host não permitido'})
        path=urlsplit(self.path).path
        if path=='/api/state': return self.reply(200,self.store.snapshot())
        if path=='/api/availability':
            data=self.store.availability.snapshot(); data['browser']=self.store.browser.snapshot()
            with connect(self.store.path) as c:
                c.execute('BEGIN')
                data['conversion']=conversion.snapshot(c); data['portfolio']=portfolio.snapshot(c)
            return self.reply(200,data)
        if path=='/api/browser': return self.reply(200,self.store.browser.snapshot())
        m=re.fullmatch(r'/api/browser/(\d{1,9})/screenshot',path)
        if m:
            try: return self.reply(200,self.store.browser.screenshot(int(m[1])),'image/png')
            except KeyError: return self.reply(404,{'error':'Evidência indisponível'})
        if path=='/api/availability/history':
            try:
                q=parse_qs(urlsplit(self.path).query,keep_blank_values=True,max_num_fields=2)
                if set(q)!={'host','hours'} or any(len(v)!=1 for v in q.values()):
                    raise ValueError('Informe host e período.')
                return self.reply(200,history(self.store.availability,q['host'][0],int(q['hours'][0])))
            except ValueError as e: return self.reply(400,{'error':str(e)})
            except KeyError: return self.reply(404,{'error':'Monitor não encontrado'})
            except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência'})
        if path=='/api/availability/transport':
            try:
                q=parse_qs(urlsplit(self.path).query,keep_blank_values=True,max_num_fields=1)
                if set(q)!={'host'} or len(q['host'])!=1:
                    raise ValueError('Informe um monitor.')
                return self.reply(200,transport_history(self.store.availability,q['host'][0]))
            except ValueError as e: return self.reply(400,{'error':str(e)})
            except KeyError: return self.reply(404,{'error':'Monitor não encontrado'})
            except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência'})
        if path=='/api/availability/performance':
            try:
                q=parse_qs(urlsplit(self.path).query,keep_blank_values=True,max_num_fields=2)
                if set(q)!={'host','hours'} or any(len(v)!=1 for v in q.values()):
                    raise ValueError('Informe host e período.')
                return self.reply(200,performance_history(self.store.availability,q['host'][0],int(q['hours'][0])))
            except ValueError as e: return self.reply(400,{'error':str(e)})
            except KeyError: return self.reply(404,{'error':'Monitor não encontrado'})
            except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência'})
        if path=='/api/reports/https.pdf':
            try:
                q=parse_qs(urlsplit(self.path).query,keep_blank_values=True,max_num_fields=2)
                if set(q)!={'host','hours'} or any(len(v)!=1 for v in q.values()):
                    raise ValueError('Informe host e período.')
                data=report_data(self.store.availability,q['host'][0],int(q['hours'][0]))
                return self.reply(200,pdf_report(data),'application/pdf',attachment='dqr-relatorio-https.pdf')
            except ValueError as e: return self.reply(400,{'error':str(e)})
            except KeyError: return self.reply(404,{'error':'Monitor não encontrado'})
            except ImportError: return self.reply(503,{'error':'Instale python3-reportlab para exportar PDF.'})
            except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência'})
        if path=='/api/health': return self.reply(200,{'status':'UP','environment':'LAB_HTTP'})
        files={'/':('index.html','text/html; charset=utf-8'),'/app.js':('app.js','text/javascript; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8')}
        if path in files:
            f,t=files[path]; return self.reply(200,(ROOT/'frontend'/f).read_bytes(),t)
        return self.reply(404,{'error':'Não encontrado'})
    def do_POST(self):
        if not self.valid_host(): return self.reply(403,{'error':'Host não permitido'})
        origin=self.headers.get('Origin'); allowed={f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'}
        if origin and origin not in allowed: return self.reply(403,{'error':'Origem não permitida'})
        if self.headers.get_content_type()!='application/json': return self.reply(415,{'error':'JSON obrigatório'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=4096: raise ValueError('Corpo inválido')
            d=json.loads(self.rfile.read(n)); path=urlsplit(self.path).path; s=self.store
            if not isinstance(d,dict): raise ValueError('Objeto obrigatório')
            if path=='/api/conversion/checks': return self.reply(201,{'id':conversion.add_check(s.availability,d.get('host'),d.get('name'),d.get('selector'),d.get('confirmed'))})
            if path=='/api/conversion/checks/archive':
                conversion.archive_check(s.availability,d.get('id')); return self.reply(200,{'ok':True})
            if path=='/api/conversion/challenges': return self.reply(201,conversion.new_challenge(s.availability,d.get('host'),d.get('name'),d.get('confirmed')))
            if path=='/api/conversion/receipt': return self.reply(200,conversion.receipt(s.availability,d.get('id'),d.get('token'),d.get('event_id')))
            if path=='/api/portfolio/clients': return self.reply(201,{'id':portfolio.create(s.availability,d.get('name'))})
            if path=='/api/portfolio/assign':
                if not s.browser.lock.acquire(blocking=False): raise ValueError('Aguarde o término da renderização.')
                try: portfolio.assign(s.availability,d.get('host'),d.get('client_id'))
                finally: s.browser.lock.release()
                return self.reply(200,{'ok':True})
            if path=='/api/portfolio/archive':
                portfolio.archive(s.availability,d.get('id')); return self.reply(200,{'ok':True})
            if path=='/api/browser/run': return self.reply(201,s.browser.run(d.get('host'),d.get('confirmed')))
            if path=='/api/availability/monitors': return self.reply(201,{'host':s.availability.create(d.get('name'),d.get('url'),d.get('authorized'))})
            if path=='/api/availability/monitors/rename':
                s.availability.rename(d.get('host'),d.get('name')); return self.reply(200,{'ok':True})
            if path=='/api/availability/monitors/state':
                s.availability.set_state(d.get('host'),d.get('state'),d.get('authorized')); return self.reply(200,{'ok':True})
            if path=='/api/availability/monitors/schedule':
                s.availability.configure_schedule(d.get('host'),d.get('interval_minutes')); return self.reply(200,{'ok':True})
            if path=='/api/availability/notifications/integrations':
                save_integration(s.availability,d.get('host'),d.get('channel'),d.get('fields'),d.get('confirmed')); return self.reply(200,{'ok':True})
            if path=='/api/availability/notifications/preferences':
                configure_notification(s.availability,d.get('host'),d.get('channel'),d.get('enabled')); return self.reply(200,{'ok':True})
            if path=='/api/availability/notifications/test':
                return self.reply(201,{'id':enqueue_test(s.availability,d.get('host'),d.get('channel'))})
            if path=='/api/availability/incidents/ack':
                s.availability.acknowledge_incident(d.get('id')); return self.reply(200,{'ok':True})
            if path=='/api/availability/run': return self.reply(200,{'result':s.availability.run(d.get('host'))})
            if path=='/api/journeys': return self.reply(201,{'id':s.create(d.get('name'),d.get('client'),d.get('mode'))})
            m=re.fullmatch(r'/api/journeys/(\d+)/(run|mode)',path)
            if m:
                jid=int(m[1]); result=s.run(jid) if m[2]=='run' else s.mode(jid,d.get('mode')); return self.reply(200,{'result':result})
            m=re.fullmatch(r'/api/incidents/(\d+)/ack',path)
            if m: s.ack(int(m[1])); return self.reply(200,{'ok':True})
            return self.reply(404,{'error':'Não encontrado'})
        except (ValueError,TypeError,OverflowError) as e: return self.reply(400,{'error':str(e)})
        except KeyError as e: return self.reply(404,{'error':str(e)})
        except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência'})

# Handler remains the internal transport used by existing protocol tests only.
# The executable always uses this authenticated boundary.
AuthenticatedHandler=secured(Handler)

def main():
    p=argparse.ArgumentParser(); p.add_argument('--port',type=int,default=8095); p.add_argument('--db',type=Path,default=ROOT/'data'/'dqr.sqlite3'); p.add_argument('--allow-host',action='append',default=[],help='Importa novo monitor HTTPS autorizado; repetível, não reativa existentes'); p.add_argument('--create-user',help='Cria usuário local; senha solicitada sem eco'); p.add_argument('--reset-password',help='Redefine senha e revoga sessões'); p.add_argument('--role',choices=ROLES,default='ADMIN'); p.add_argument('--mfa',action='store_true',help='Exige TOTP para novo usuário'); a=p.parse_args()
    if a.create_user and a.reset_password: p.error('Selecione apenas uma operação de identidade.')
    if a.mfa and not a.create_user: p.error('--mfa exige --create-user.')
    os.umask(0o077)
    a.db=a.db.resolve(); a.db.parent.mkdir(parents=True,exist_ok=True)
    auth=Auth(a.db,connect); os.chmod(a.db,0o600)
    if a.create_user or a.reset_password:
        try:
            password=getpass.getpass('Senha (12 a 128 caracteres): ')
            if password!=getpass.getpass('Confirme a senha: '): raise ValueError('Senhas diferentes.')
            secret=None
            if a.mfa:
                secret=new_totp_secret(); print('Cadastre esta chave TOTP no autenticador (6 dígitos, 30 segundos): '+secret)
                if matching_step(secret,getpass.getpass('Código do autenticador: '),int(time.time())) is None: raise ValueError('Código TOTP inválido.')
            if a.create_user: auth.create_user(a.create_user,password,a.role,secret)
            else: auth.reset_password(a.reset_password,password)
            print('Operação de identidade concluída.'); return
        except (ValueError,sqlite3.Error) as e: p.exit(1,str(e)+'\n')
    # Prevent two DQR processes scheduling the same database. Lock releases on exit.
    fd=os.open(str(a.db)+'.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: os.close(fd); p.exit(1,'Banco já utilizado por outra instância DQR.\n')
    lab=None; thread=None; scheduler=None; notification_worker=None
    def interrupt(signum, frame):
        # Ignore subsequent Ctrl+C while the first interruption unwinds/cleans up.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise KeyboardInterrupt
    previous=signal.signal(signal.SIGINT,interrupt)
    try:
        lab=LabServer(); thread=threading.Thread(target=lab.serve_forever,daemon=True); thread.start()
        store=Store(a.db,f'http://127.0.0.1:{lab.server_port}',a.allow_host)
        with ThreadingHTTPServer(('127.0.0.1',a.port),AuthenticatedHandler) as server:
            server.store=store; server.auth=auth; scheduler=Scheduler(store.availability); scheduler.start(); notification_worker=NotificationWorker(store.availability); notification_worker.start(); print(f'DQR laboratório: http://127.0.0.1:{server.server_port}',flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        try:
            if scheduler is not None:
                scheduler.stop()
            if notification_worker is not None:
                notification_worker.stop()
            if lab is not None:
                if thread is not None and thread.is_alive():
                    lab.shutdown(); thread.join()
                lab.server_close()
        finally:
            signal.signal(signal.SIGINT,previous); os.close(fd)
if __name__=='__main__': main()
