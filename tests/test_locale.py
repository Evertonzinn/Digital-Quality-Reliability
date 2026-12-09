import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError
from server import Store, Auth, connect, AuthenticatedHandler
import locale_config as lc
from reports import report_data, pdf_report
from notifications import message
from billing import snapshot
from string import Formatter

class LocaleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'one.db'
        self.store=Store(self.db,'http://127.0.0.1:12345'); self.av=self.store.availability
        self.av.create('A & B','example.com',True)
    def test_defaults_validation_and_isolation(self):
        other=Store(self.db.with_name('two.db'),'http://127.0.0.1:12345')
        with connect(self.db) as c: before=snapshot(c)
        for value in ('en-US','de-DE','pt-BR'):
            lc.save(self.av,value)
            with connect(self.db) as c: self.assertEqual(lc.get(c),value); self.assertEqual(snapshot(c),before)
            with connect(other.path) as c: self.assertEqual(lc.get(c),'pt-BR')
        for invalid in (None,{},'fr-FR','<script>'):
            with self.assertRaises(ValueError): lc.save(self.av,invalid)
        lc.save(self.av,'de-DE'); Store(self.db,'http://127.0.0.1:12345')
        with connect(self.db) as c:self.assertEqual(lc.get(c),'de-DE')
    def test_catalog_and_pdf(self):
        for key,translations in lc.CATALOG.items():
            self.assertEqual(set(translations),{'en-US','de-DE'})
            fields=lambda s:{name for _,name,_,_ in Formatter().parse(s) if name is not None}
            for val in translations.values():self.assertEqual(fields(val),fields(key))
        for code,title in [('pt-BR','Relatório de confiabilidade digital'),('en-US','Digital reliability report'),('de-DE','Bericht zur digitalen Zuverlässigkeit')]:
            lc.save(self.av,code); d=report_data(self.av,'example.com',24)
            self.assertEqual(d['locale'],code); self.assertEqual(d['monitor']['name'],'A & B'); self.assertEqual(lc.tr(code,'Relatório de confiabilidade digital'),title)
            self.assertTrue(pdf_report(d).startswith(b'%PDF-'))
    def test_notification_locales(self):
        p=dict(event='TEST',host='example.com',event_id='x',incident_id=None)
        for code,expected in [('pt-BR','Teste de notificação'),('en-US','Notification test'),('de-DE','Benachrichtigungstest')]:
            msg=message(p,code);self.assertIn(expected,msg);self.assertIn('example.com',msg);self.assertIn('x',msg)
    def test_admin_http_and_csrf(self):
        auth=Auth(self.db,connect)
        auth.create_user('admin','example-password-123','ADMIN');auth.create_user('viewer','example-password-123','VIEWER')
        server=ThreadingHTTPServer(('127.0.0.1',0),AuthenticatedHandler);server.store=self.store;server.auth=auth
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();self.addCleanup(server.server_close);self.addCleanup(thread.join);self.addCleanup(server.shutdown)
        base=f'http://127.0.0.1:{server.server_port}';op=build_opener(ProxyHandler({}))
        def call(path,token=None,csrf=None,data=None):
            headers={}
            if token:headers['Cookie']=f'dqr_session_{server.server_port}='+token
            if data is not None:headers.update({'Content-Type':'application/json','Origin':base})
            if csrf:headers['X-DQR-CSRF']=csrf
            req=Request(base+path,headers=headers,data=json.dumps(data).encode() if data is not None else None)
            try:r=op.open(req,timeout=8)
            except HTTPError as e:r=e
            with r:return r.status,r.read()
        _,token=auth.login('admin','example-password-123',None);_,viewer=auth.login('viewer','example-password-123',None)
        csrf=auth.session(token)['csrf']; vcsrf=auth.session(viewer)['csrf']
        self.assertEqual(call('/api/locale',data={'locale':'de-DE'})[0],401)
        self.assertEqual(call('/api/locale',token,data={'locale':'de-DE'})[0],403)
        self.assertEqual(call('/api/locale',viewer,vcsrf,{'locale':'de-DE'})[0],403)
        self.assertEqual(call('/api/locale',token,csrf,{'locale':'de-DE','currency':'EUR'})[0],400)
        self.assertEqual(call('/api/locale',token,csrf,{'locale':'de-DE'})[0],200)
        self.assertEqual(json.loads(call('/api/auth/session',viewer)[1])['locale'],'de-DE')
        self.assertIn(b'lang="de-DE"',call('/',viewer)[1]);self.assertIn(b'globalThis.DQR_I18N=',call('/i18n.js')[1])
        self.assertEqual(json.loads(call('/api/billing',token)[1])['currency'],'BRL')
        self.assertTrue(any(r['action']=='/api/locale' for r in auth.recent_audit()))
