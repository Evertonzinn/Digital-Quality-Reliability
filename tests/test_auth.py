import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from server import Store, AuthenticatedHandler, connect
from auth import Auth, totp, new_totp_secret, MAX_ATTEMPTS, ABSOLUTE, IDLE

PASSWORD='a-long-local-password-123'

class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'one.sqlite3'; self.auth=Auth(self.db,connect)
        self.auth.create_user('admin',PASSWORD,'ADMIN')

    def test_hash_session_expiry_and_reset(self):
        status,token=self.auth.login('admin',PASSWORD,'',now=10000);self.assertEqual(status,200)
        session=self.auth.session(token,10001);self.assertEqual(session['role'],'ADMIN')
        with connect(self.db) as c:
            row=c.execute('SELECT * FROM auth_users').fetchone();self.assertNotEqual(row['verifier'],PASSWORD.encode())
            self.assertNotEqual(c.execute('SELECT digest FROM auth_sessions').fetchone()[0],token)
        self.assertIsNone(self.auth.session(token,10000+IDLE+1))
        _,token=self.auth.login('admin',PASSWORD,'',now=20000)
        self.auth.reset_password('admin','a-different-password-456')
        self.assertIsNone(self.auth.session(token,20001));self.assertEqual(self.auth.login('admin',PASSWORD,'',now=20002)[0],401)

    def test_persistent_global_login_limit(self):
        for _ in range(MAX_ATTEMPTS): self.assertEqual(self.auth.login('missing',PASSWORD,'',now=10000)[0],401)
        fresh=Auth(self.db,connect)
        self.assertEqual(fresh.login('admin',PASSWORD,'',now=10001)[0],429)
        self.assertEqual(fresh.login('admin',PASSWORD,'',now=10300)[0],200)

    def test_mfa_replay_and_encryption(self):
        secret=new_totp_secret();self.auth.create_user('mfa',PASSWORD,'ADMIN',secret)
        now=12000; code=totp(secret,now//30)
        self.assertEqual(self.auth.login('mfa',PASSWORD,'',now)[0],401)
        self.assertEqual(self.auth.login('mfa',PASSWORD,code,now)[0],200)
        self.assertEqual(self.auth.login('mfa',PASSWORD,code,now)[0],401)
        with connect(self.db) as c: self.assertNotIn(secret.encode(),c.execute("SELECT totp FROM auth_users WHERE username='mfa'").fetchone()[0])
        Path(str(self.db)+'.key').unlink()
        self.assertEqual(self.auth.login('mfa',PASSWORD,totp(secret,now//30+1),now+30)[0],401)

    def test_invalid_password_unicode(self):
        self.assertEqual(self.auth.login('admin','a'*12+'\ud800','',10000)[0],401)

    def serve(self,db,auth):
        server=ThreadingHTTPServer(('127.0.0.1',0),AuthenticatedHandler)
        server.store=Store(db,'http://127.0.0.1:12345');server.auth=auth
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        self.addCleanup(server.server_close);self.addCleanup(t.join);self.addCleanup(server.shutdown)
        return server, f'http://127.0.0.1:{server.server_port}'

    def test_http_boundary_and_cross_database_isolation(self):
        a,base=self.serve(self.db,self.auth)
        otherdb=Path(self.tmp.name)/'two.sqlite3';other=Auth(otherdb,connect);other.create_user('admin',PASSWORD,'ADMIN')
        b,base2=self.serve(otherdb,other)
        a.store.availability.create('Only organization A','https://example.com',True)
        self.auth.create_user('viewer',PASSWORD,'VIEWER');self.auth.create_user('operator',PASSWORD,'OPERATOR')
        op=build_opener(ProxyHandler({}))
        def call(url,path,data=None,cookie=None,csrf=None,origin=True):
            headers={}
            if data is not None:
                headers['Content-Type']='application/json'
                if origin: headers['Origin']=url
            if cookie:headers['Cookie']=cookie
            if csrf:headers['X-DQR-CSRF']=csrf
            req=Request(url+path,data=None if data is None else json.dumps(data).encode(),headers=headers)
            try:r=op.open(req,timeout=5)
            except HTTPError as e:r=e
            with r:return r.code,r.read(),r.headers
        def login(user):
            code,_,headers=call(base,'/api/auth/login',{'username':user,'password':PASSWORD});self.assertEqual(code,200)
            cookie=headers['Set-Cookie'].split(';')[0];self.assertIn('HttpOnly',headers['Set-Cookie']);self.assertIn('SameSite=Strict',headers['Set-Cookie'])
            session=json.loads(call(base,'/api/auth/session',cookie=cookie)[1]);return cookie,session['csrf']
        for route in ['/api/state','/api/availability','/api/browser/1/screenshot','/api/reports/https.pdf?host=example.com&hours=24','/api/auth/audit']:
            self.assertEqual(call(base,route)[0],401)
        self.assertEqual(call(base,'/api/auth/login',{'username':'admin','password':PASSWORD},origin=False)[0],403)
        admin,csrf=login('admin');viewer,vcsrf=login('viewer');operator,ocsrf=login('operator')
        self.assertIn(b'Only organization A',call(base,'/api/availability',cookie=admin)[1])
        forged=admin.replace(f'dqr_session_{a.server_port}',f'dqr_session_{b.server_port}')
        self.assertEqual(call(base2,'/api/availability',cookie=forged)[0],401)
        _,_,hdr=call(base2,'/api/auth/login',{'username':'admin','password':PASSWORD})
        cookie2=hdr['Set-Cookie'].split(';')[0]
        self.assertNotIn(b'Only organization A',call(base2,'/api/availability',cookie=cookie2)[1])
        path='/api/availability/monitors/rename';payload={'host':'example.com','name':'New'}
        self.assertEqual(call(base,path,payload,admin)[0],403)
        self.assertEqual(call(base,path,payload,admin,csrf,False)[0],403)
        self.assertEqual(call(base,path,payload,viewer,vcsrf)[0],403)
        self.assertEqual(call(base,path,payload,operator,ocsrf)[0],403)
        self.assertEqual(call(base,path,payload,admin,csrf)[0],200)
        self.assertEqual(call(base,'/api/auth/audit',cookie=viewer)[0],403)
        self.assertEqual(call(base,'/api/maintenance',cookie=viewer)[0],403)
        self.assertEqual(call(base,'/api/maintenance',cookie=operator)[0],403)
        self.assertEqual(call(base,'/api/maintenance',cookie=admin)[0],200)
        self.assertEqual(call(base,'/api/billing')[0],401)
        self.assertEqual(call(base,'/api/billing',cookie=viewer)[0],403)
        self.assertEqual(call(base,'/api/billing',cookie=operator)[0],403)
        self.assertEqual(call(base,'/api/billing',cookie=admin)[0],200)
        self.assertEqual(call(base,'/api/billing',{'plan':'AGENCY_V1'},admin,csrf)[0],404)
        logs=call(base,'/api/auth/audit',cookie=admin)[1];self.assertIn(b'/api/availability/monitors/rename',logs);self.assertNotIn(PASSWORD.encode(),logs)
        self.assertEqual(call(base,'/api/auth/logout',{},admin,csrf)[0],200)
        self.assertEqual(call(base,'/api/state',cookie=admin)[0],401)

if __name__=='__main__':unittest.main()
