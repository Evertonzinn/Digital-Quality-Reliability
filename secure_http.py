"""HTTP security boundary for the loopback server. No public deployment support."""
import hmac
import json
import re
import sqlite3
from http.cookies import SimpleCookie, CookieError
from urllib.parse import urlsplit
from pathlib import Path
from auth import can_post

AUDIT_ROUTES={'/api/auth/logout','/api/journeys','/api/conversion/checks','/api/conversion/checks/archive','/api/conversion/challenges','/api/conversion/receipt','/api/portfolio/clients','/api/portfolio/assign','/api/portfolio/archive','/api/browser/run','/api/availability/monitors','/api/availability/monitors/rename','/api/availability/monitors/state','/api/availability/monitors/schedule','/api/availability/notifications/integrations','/api/availability/notifications/preferences','/api/availability/notifications/test','/api/availability/incidents/ack','/api/availability/run'}


def secured(handler):
    class SecureHandler(handler):
        def session_token(self):
            try:
                c=SimpleCookie(); c.load(self.headers.get('Cookie',''))
                morsel=c.get(self.cookie_name()); return morsel.value if morsel else None
            except CookieError: return None

        def cookie_name(self): return 'dqr_session_'+str(self.server.server_port)

        def origin_ok(self):
            return self.headers.get('Origin') in (f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}')

        def end_headers(self):
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('X-Frame-Options','DENY')
            if getattr(self,'session_cookie',None): self.send_header('Set-Cookie',self.session_cookie)
            super().end_headers()

        def reply(self,status,data,ctype='application/json; charset=utf-8',attachment=None):
            actor=getattr(self,'audit_actor',None)
            if actor:
                # Only fixed endpoint shapes, never query strings, bodies or secrets.
                path=urlsplit(self.path).path
                action=path if path in AUDIT_ROUTES or re.fullmatch(r'/api/(?:journeys/[0-9]{1,9}/(?:run|mode)|incidents/[0-9]{1,9}/ack)',path) else 'UNKNOWN_API'
                self.audit_actor=None
                try: self.server.auth.audit(actor,action,status)
                except sqlite3.Error: return super().reply(500,{'error':'Falha no registro de auditoria; confira o estado da operação antes de repetir.'})
            return super().reply(status,data,ctype,attachment)

        def do_GET(self):
            if not self.valid_host(): return self.reply(403,{'error':'Host não permitido'})
            path=urlsplit(self.path).path
            session=self.server.auth.session(self.session_token())
            if path in ('/','/login.js') and not session:
                ROOT=Path(__file__).resolve().parent
                file='login.html' if path=='/' else 'login.js'
                return self.reply(200,(ROOT/'frontend'/file).read_bytes(),'text/html; charset=utf-8' if path=='/' else 'text/javascript; charset=utf-8')
            if path=='/style.css': return super().do_GET()
            if path=='/api/health': return self.reply(200,{'status':'UP'})
            if not session: return self.reply(401,{'error':'Autenticação necessária.'})
            if path=='/api/auth/session': return self.reply(200,session)
            if path=='/api/auth/audit':
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                return self.reply(200,{'items':self.server.auth.recent_audit()})
            if path=='/api/reports/https.pdf' or re.fullmatch(r'/api/browser/[0-9]{1,9}/screenshot',path):
                self.server.auth.audit(session['username'],'READ_EVIDENCE_REQUEST',0)
            return super().do_GET()

        def do_POST(self):
            if not self.valid_host() or not self.origin_ok(): return self.reply(403,{'error':'Origem não permitida.'})
            path=urlsplit(self.path).path
            if path=='/api/auth/login':
                if self.headers.get_content_type()!='application/json': return self.reply(415,{'error':'JSON obrigatório.'})
                try:
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=4096: raise ValueError()
                    data=json.loads(self.rfile.read(size))
                    if not isinstance(data,dict): raise ValueError()
                except (ValueError,TypeError,UnicodeError): return self.reply(400,{'error':'Requisição inválida.'})
                status,token=self.server.auth.login(data.get('username'),data.get('password'),data.get('code'))
                if status!=200: return self.reply(status,{'error':'Credenciais inválidas.' if status==401 else 'Muitas tentativas. Tente novamente mais tarde.'})
                self.session_cookie=f'{self.cookie_name()}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800'
                return self.reply(200,{'ok':True})
            token=self.session_token(); session=self.server.auth.session(token)
            if not session: return self.reply(401,{'error':'Autenticação necessária.'})
            self.audit_actor=session['username']
            csrf=self.headers.get('X-DQR-CSRF','')
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}',csrf) or not hmac.compare_digest(session['csrf'],csrf): return self.reply(403,{'error':'CSRF inválido.'})
            if not can_post(session['role'],path): return self.reply(403,{'error':'Permissão insuficiente.'})
            if path=='/api/auth/logout':
                self.server.auth.logout(token)
                self.session_cookie=f'{self.cookie_name()}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
                return self.reply(200,{'ok':True})
            return super().do_POST()
    return SecureHandler
