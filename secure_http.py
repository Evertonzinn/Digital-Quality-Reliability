"""HTTP security boundary for the loopback server. No public deployment support."""
import hmac
import json
import re
import sqlite3
from http.cookies import SimpleCookie, CookieError
from urllib.parse import urlsplit, parse_qs
import portal
import locale_config
from pathlib import Path
from auth import can_post, TOKEN
from tenancy import SLUG, DEFAULT

AUDIT_ROUTES={'/api/locale','/api/portal/admin/brand','/api/portal/admin/accounts','/api/portal/admin/revoke','/api/auth/logout','/api/journeys','/api/conversion/checks','/api/conversion/checks/archive','/api/conversion/challenges','/api/conversion/receipt','/api/portfolio/clients','/api/portfolio/assign','/api/portfolio/archive','/api/browser/run','/api/availability/monitors','/api/availability/monitors/rename','/api/availability/monitors/state','/api/availability/monitors/schedule','/api/availability/notifications/integrations','/api/availability/notifications/preferences','/api/availability/notifications/test','/api/availability/incidents/ack','/api/availability/run'}


def secured(handler):
    class SecureHandler(handler):
        def cookie_value(self):
            try:
                c=SimpleCookie(); c.load(self.headers.get('Cookie',''))
                morsel=c.get(self.cookie_name()); return morsel.value if morsel else None
            except CookieError: return None

        def tenant_mode(self): return hasattr(self.server, 'organizations')

        def cookie_name(self):
            return ('dqr_org_session_' if self.tenant_mode() else 'dqr_session_')+str(self.server.server_port)

        def select_context(self, key=None):
            self.context = None
            if not self.tenant_mode():
                self.context=self.server
                return key in (None,'',DEFAULT)
            if key is None:
                raw=self.cookie_value() or ''
                key,sep,token=raw.partition('.')
                if not sep or not TOKEN.fullmatch(token): return False
            if not isinstance(key,str) or not SLUG.fullmatch(key): return False
            self.context=self.server.organizations.get(key)
            return self.context is not None

        def session_token(self):
            raw=self.cookie_value()
            if not self.tenant_mode(): return raw
            if not raw or self.context is None: return None
            key,sep,token=raw.partition('.')
            return token if sep and key==self.context.slug and TOKEN.fullmatch(token) else None

        def current_session(self):
            if not self.select_context(): return None
            result=self.context.auth.session(self.session_token())
            if result and self.tenant_mode():
                result.update(organization=self.context.slug,organization_name=self.context.name)
            if result:
                with self.context.auth.connect(self.context.auth.db) as c: result['locale']=locale_config.get(c)
            return result

        def localized_page(self,file,locale):
            source=(Path(__file__).resolve().parent/'frontend'/file).read_text(encoding='utf-8')
            return self.reply(200,locale_config.localize_html(source,locale).encode(),'text/html; charset=utf-8')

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
                try: self.context.auth.audit(actor,action,status)
                except sqlite3.Error: return super().reply(500,{'error':'Falha no registro de auditoria; confira o estado da operação antes de repetir.'})
            return super().reply(status,data,ctype,attachment)

        def do_GET(self):
            if not self.valid_host(): return self.reply(403,{'error':'Host não permitido'})
            path=urlsplit(self.path).path
            session=self.current_session()
            if path in ('/','/login.js') and not session:
                ROOT=Path(__file__).resolve().parent
                file='login.html' if path=='/' else 'login.js'
                return self.reply(200,(ROOT/'frontend'/file).read_bytes(),'text/html; charset=utf-8' if path=='/' else 'text/javascript; charset=utf-8')
            if path=='/i18n.js':
                catalog=json.dumps(locale_config.CATALOG,ensure_ascii=True)
                body='globalThis.DQR_I18N='+catalog+';'
                return self.reply(200,body.encode(),'text/javascript; charset=utf-8')
            if path=='/style.css': return super().do_GET()
            if path=='/api/health': return self.reply(200,{'status':'UP'})
            if path=='/api/ready':
                from runtime_health import ready
                ok=ready(self.server)
                return self.reply(200 if ok else 503,{'status':'READY' if ok else 'NOT_READY'})
            if not session: return self.reply(401,{'error':'Autenticação necessária.'})
            if path=='/api/auth/session': return self.reply(200,session)
            expected=self.headers.get('X-DQR-Organization')
            if expected is not None and expected!=session.get('organization'):
                return self.reply(409,{'error':'Organização da aba mudou. Recarregue a página.'})
            # Explicit deny-by-default boundary for customer accounts, including all
            # legacy APIs, direct evidence URLs, and future operational routes.
            if session.get('client_id') is not None:
                try:
                    if path=='/': return self.localized_page('portal.html',session['locale'])
                    if path=='/portal.js':
                        root=Path(__file__).resolve().parent/'frontend'
                        return self.reply(200,(root/('portal.html' if path=='/' else 'portal.js')).read_bytes(),'text/html; charset=utf-8' if path=='/' else 'text/javascript; charset=utf-8')
                    if path=='/api/portal/dashboard' and not urlsplit(self.path).query:
                        return self.reply(200,portal.dashboard(self.context.store.availability,session['username']))
                    if path=='/api/portal/report.pdf':
                        from reports import report_data,pdf_report
                        q=parse_qs(urlsplit(self.path).query,keep_blank_values=True,max_num_fields=2)
                        if set(q)!={'host','hours'} or any(len(v)!=1 for v in q.values()): raise ValueError('Informe host e período.')
                        data=report_data(self.context.store.availability,q['host'][0],int(q['hours'][0]),customer_username=session['username'])
                        self.context.auth.audit(session['username'],'READ_PORTAL_REPORT',200)
                        return self.reply(200,pdf_report(data),'application/pdf',attachment='relatorio-confiabilidade.pdf')
                except PermissionError: return self.reply(403,{'error':'Cliente não autorizado.'})
                except KeyError: return self.reply(404,{'error':'Monitor não encontrado.'})
                except ValueError as e: return self.reply(400,{'error':str(e)})
                except ImportError: return self.reply(503,{'error':'Instale python3-reportlab.'})
                except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência.'})
                return self.reply(403,{'error':'Acesso restrito ao portal do cliente.'})
            if path in ('/portal-admin','/portal-admin.js','/api/portal/admin'):
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                if urlsplit(self.path).query: return self.reply(400,{'error':'Parâmetros não permitidos.'})
                if path=='/api/portal/admin':
                    try: return self.reply(200,portal.administration(self.context.store.availability))
                    except (sqlite3.Error,ValueError): return self.reply(500,{'error':'Falha de leitura.'})
                if path=='/portal-admin': return self.localized_page('portal-admin.html',session['locale'])
                root=Path(__file__).resolve().parent/'frontend'
                return self.reply(200,(root/('portal-admin.html' if path=='/portal-admin' else 'portal-admin.js')).read_bytes(),'text/html; charset=utf-8' if path=='/portal-admin' else 'text/javascript; charset=utf-8')
            if self.tenant_mode() and re.fullmatch(r'/api/browser/[0-9]{1,9}/screenshot',path):
                if urlsplit(self.path).query!='organization='+session['organization']:
                    return self.reply(409,{'error':'Organização da evidência divergente.'})
            if path in ('/billing','/billing.js','/api/billing'):
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                if urlsplit(self.path).query: return self.reply(400,{'error':'Parâmetros não permitidos.'})
                if path=='/api/billing':
                    import billing
                    try:
                        av=self.context.store.availability
                        with av.connect(av.db) as c:
                            c.execute('BEGIN')
                            return self.reply(200,billing.snapshot(c))
                    except (sqlite3.Error,ValueError): return self.reply(500,{'error':'Falha de leitura comercial.'})
                if path=='/billing': return self.localized_page('billing.html',session['locale'])
                root=Path(__file__).resolve().parent/'frontend'
                return self.reply(200,(root/('billing.html' if path=='/billing' else 'billing.js')).read_bytes(),'text/html; charset=utf-8' if path=='/billing' else 'text/javascript; charset=utf-8')
            if path=='/': return self.localized_page('index.html',session['locale'])
            if path=='/api/maintenance':
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                if urlsplit(self.path).query: return self.reply(400,{'error':'Parâmetros não permitidos.'})
                try:
                    from maintenance import snapshot
                    return self.reply(200,snapshot(self.context.store.path))
                except (sqlite3.Error,OSError,ValueError): return self.reply(500,{'error':'Falha na leitura de armazenamento.'})
            if path=='/api/auth/audit':
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                return self.reply(200,{'items':self.context.auth.recent_audit()})
            if path=='/api/reports/https.pdf' or re.fullmatch(r'/api/browser/[0-9]{1,9}/screenshot',path):
                self.context.auth.audit(session['username'],'READ_EVIDENCE_REQUEST',0)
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
                if not isinstance(data.get('organization',DEFAULT),str) or not self.select_context(data.get('organization',DEFAULT)):
                    return self.reply(401,{'error':'Credenciais inválidas.'})
                status,token=self.context.auth.login(data.get('username'),data.get('password'),data.get('code'))
                if status!=200: return self.reply(status,{'error':'Credenciais inválidas.' if status==401 else 'Muitas tentativas. Tente novamente mais tarde.'})
                if self.tenant_mode(): token=self.context.slug+'.'+token
                self.session_cookie=f'{self.cookie_name()}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800'
                return self.reply(200,{'ok':True})
            session=self.current_session(); token=self.session_token()
            if not session: return self.reply(401,{'error':'Autenticação necessária.'})
            self.audit_actor=session['username']
            expected=self.headers.get('X-DQR-Organization')
            if expected is not None and expected!=session.get('organization'):
                return self.reply(409,{'error':'Organização da aba mudou. Recarregue a página.'})
            csrf=self.headers.get('X-DQR-CSRF','')
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}',csrf) or not hmac.compare_digest(session['csrf'],csrf): return self.reply(403,{'error':'CSRF inválido.'})
            if session.get('client_id') is not None and path!='/api/auth/logout': return self.reply(403,{'error':'Portal somente leitura.'})
            if not can_post(session['role'],path): return self.reply(403,{'error':'Permissão insuficiente.'})
            if path=='/api/auth/logout':
                self.context.auth.logout(token)
                self.session_cookie=f'{self.cookie_name()}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
                return self.reply(200,{'ok':True})
            if path=='/api/locale':
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                if self.headers.get_content_type()!='application/json': return self.reply(415,{'error':'JSON obrigatório.'})
                try:
                    n=int(self.headers.get('Content-Length','0'))
                    if not 0<n<=128: raise ValueError('Corpo inválido.')
                    d=json.loads(self.rfile.read(n))
                    if not isinstance(d,dict) or set(d)!={'locale'}: raise ValueError('Informe somente o idioma.')
                    locale_config.save(self.context.store.availability,d['locale'])
                    return self.reply(200,{'ok':True})
                except (ValueError,UnicodeError,TypeError): return self.reply(400,{'error':'Idioma inválido.'})
                except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência.'})
            if path in ('/api/portal/admin/brand','/api/portal/admin/accounts','/api/portal/admin/revoke'):
                if session['role']!='ADMIN': return self.reply(403,{'error':'Acesso negado.'})
                if self.headers.get_content_type()!='application/json': return self.reply(415,{'error':'JSON obrigatório.'})
                try:
                    n=int(self.headers.get('Content-Length','0'))
                    if not 0<n<=4096: raise ValueError('Corpo inválido.')
                    data=json.loads(self.rfile.read(n))
                    if not isinstance(data,dict): raise ValueError('Objeto obrigatório.')
                    av=self.context.store.availability
                    if path.endswith('/brand'):
                        portal.save_brand(av,data.get('name'),data.get('color'))
                    elif path.endswith('/accounts'):
                        if type(data.get('client_id')) is not int or data['client_id']<1: raise ValueError('Cliente inválido.')
                        self.context.auth.create_user(data.get('username'),data.get('password'),'VIEWER',client_id=data['client_id'],actor=session['username'])
                        return self.reply(201,{'ok':True})
                    else: portal.revoke(av,data.get('username'),session['username'])
                    return self.reply(200,{'ok':True})
                except (ValueError,TypeError,UnicodeError,OverflowError) as e: return self.reply(400,{'error':str(e)})
                except KeyError: return self.reply(404,{'error':'Conta não encontrada.'})
                except sqlite3.Error: return self.reply(500,{'error':'Falha de persistência.'})
            return super().do_POST()
    return SecureHandler
