"""Independent Master HTTP listener. Local development only; never proxy publicly."""
import argparse
import getpass
import hmac
import json
import os
import sqlite3
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie,CookieError
from auth import new_totp_secret,matching_step,valid_password,USERNAME
from tenancy import exclusive,slug
from master.authentication import Identity
from master import operations

ROOT=Path(__file__).resolve().parent
COOKIE='dqr_master_session'
ASSETS={'/':('index.html','text/html; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8'),'/app.js':('app.js','text/javascript; charset=utf-8')}

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10);super().setup()
    def log_message(self,*args):pass
    def host_ok(self):return self.headers.get('Host')==f'localhost:{self.server.server_port}'
    def reply(self,status,data,ctype='application/json; charset=utf-8',cookie=None):
        body=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','DENY');self.send_header('Referrer-Policy','no-referrer');self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:self.send_header('Set-Cookie',cookie)
        self.end_headers();self.wfile.write(body)
    def token(self):
        try:
            c=SimpleCookie();c.load(self.headers.get('Cookie',''));return c[COOKIE].value if COOKIE in c else None
        except CookieError:return None
    def session(self):return self.server.identity.session(self.token())
    def do_GET(self):
        if not self.host_ok():return self.reply(403,{'error':'Host não permitido. Use localhost.'})
        try:
            if self.path in ASSETS:
                name,ctype=ASSETS[self.path];return self.reply(200,(ROOT/'frontend'/name).read_bytes(),ctype)
            if self.path=='/api/health':return self.reply(200,{'status':'UP'})
            session=self.session()
            if not session:return self.reply(401,{'error':'Autenticação Master necessária.'})
            if self.path=='/api/session':return self.reply(200,session)
            if self.path=='/api/dashboard':return self.reply(200,operations.dashboard(self.server.data_dir))
            if self.path=='/api/audit':return self.reply(200,{'items':self.server.identity.recent()})
            return self.reply(404,{'error':'Rota inexistente.'})
        except (OSError,ValueError,sqlite3.Error):return self.reply(503,{'error':'Dados indisponíveis. Inicialize o workspace e confira os bancos.'})
    def body(self):
        if self.headers.get_content_type()!='application/json' or self.headers.get('Transfer-Encoding'):raise ValueError('JSON obrigatório.')
        length=int(self.headers.get('Content-Length','0'))
        if not 0<length<=4096:raise ValueError('Corpo inválido.')
        data=json.loads(self.rfile.read(length))
        if not isinstance(data,dict):raise ValueError('Objeto obrigatório.')
        return data
    def do_POST(self):
        if not self.host_ok() or self.headers.get('Origin')!=f'http://localhost:{self.server.server_port}':return self.reply(403,{'error':'Origem não permitida.'})
        identity=self.server.identity
        try:
            d=self.body()
            if self.path=='/api/login':
                if set(d)!={'username','password','code'}:raise ValueError('Credenciais inválidas.')
                status,token=identity.login(d['username'],d['password'],d['code'])
                if status!=200:return self.reply(status,{'error':'Credenciais ou MFA inválidos, ou limite de tentativas atingido.'})
                return self.reply(200,{'ok':True},cookie=f'{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=14400')
            session=self.session()
            if not session:return self.reply(401,{'error':'Autenticação Master necessária.'})
            if not hmac.compare_digest(session['csrf'],self.headers.get('X-DQR-Master-CSRF','')):return self.reply(403,{'error':'CSRF inválido.'})
            if self.path=='/api/logout':
                identity.logout(self.token());return self.reply(200,{'ok':True},cookie=f'{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0')
            fields={'/api/organizations':{'slug','name','username','password','plan','state','ends','code','confirmed'},'/api/contracts':{'slug','plan','state','ends','revision','code','confirmed'}}
            if self.path not in fields:return self.reply(404,{'error':'Rota inexistente.'})
            if set(d)!=fields[self.path] or d['confirmed'] is not True:raise ValueError('Confirmação explícita obrigatória.')
            target=slug(d['slug']);action='CREATE_ORG' if self.path=='/api/organizations' else 'CHANGE_CONTRACT'
            if not identity.step_up(session,d['code']):return self.reply(403,{'error':'Informe um novo código MFA válido. Aguarde o próximo código se já foi usado.'})
            identity.audit(session['username'],action,target,'INTENT')
            try:
                if action=='CREATE_ORG':operations.create_org(self.server.data_dir,target,d['name'],d['username'],d['password'],d['plan'],d['state'],d['ends'])
                else:operations.change_contract(self.server.data_dir,target,d['plan'],d['state'],d['ends'],d['revision'])
            except BlockingIOError:
                identity.audit(session['username'],action,target,'BLOCKED');return self.reply(409,{'error':'Manutenção exclusiva em andamento ou versão antiga do workspace. Confira o ambiente e tente novamente.'})
            except (ValueError,TypeError,sqlite3.Error,OSError):
                identity.audit(session['username'],action,target,'FAILED');return self.reply(409,{'error':'Operação recusada. Confira os campos, o limite de organizações e a revisão/limites do contrato.'})
            identity.audit(session['username'],action,target,'OK');return self.reply(200,{'ok':True})
        except (ValueError,TypeError,UnicodeError):return self.reply(400,{'error':'Requisição inválida.'})
        except (sqlite3.Error,OSError):return self.reply(503,{'error':'Falha de persistência. Atualize os dados antes de repetir.'})


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data-dir',type=Path,default=ROOT.parent/'data');p.add_argument('--state-dir',type=Path,default=ROOT/'data');p.add_argument('--port',type=int,default=8097);p.add_argument('--create-owner');a=p.parse_args()
    os.umask(0o077)
    state=a.state_dir.resolve();data=a.data_dir.resolve()
    if state==data or state in data.parents or data in state.parents:p.error('O estado Master deve estar fora dos dados de clientes.')
    try:
        identity=Identity(a.state_dir)
        with exclusive(identity.db):
            if a.create_owner:
                if not USERNAME.fullmatch(a.create_owner):raise ValueError('Nome de usuário inválido.')
                pw=getpass.getpass('Senha Master (12–128 caracteres): ')
                if not valid_password(pw) or pw!=getpass.getpass('Confirme a senha: '):raise ValueError('Senhas inválidas ou diferentes.')
                secret=new_totp_secret();print('Cadastre esta chave TOTP no autenticador (6 dígitos, 30 segundos, SHA1): '+secret)
                step=matching_step(secret,getpass.getpass('Código MFA: '),int(time.time()))
                if step is None:raise ValueError('Código inválido.')
                identity.create(a.create_owner,pw,secret,step);print('Master criado. Aguarde o próximo código MFA para entrar.');return
            with ThreadingHTTPServer(('127.0.0.1',a.port),Handler) as server:
                server.identity=identity;server.data_dir=data
                print(f'DQR Master: http://localhost:{server.server_port}',flush=True)
                try:server.serve_forever()
                except KeyboardInterrupt:pass
    except (OSError,ValueError,sqlite3.Error) as e:p.exit(1,str(e)+'\n')

if __name__=='__main__':main()
