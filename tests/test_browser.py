import base64
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from server import Store, Handler
from browser_engine import docker_command, normalize_result, BrowserEngine, broker_fetch, execute
from browser_fetch import request_target, fetch, MAX_BODY

SAMPLE={'http':200,'navigation':True,'body_present':True,'requests':2,'blocked':0,'failed':0,'http_errors':0,'js_errors':0}
# Protocol fixture, never presented as an actual browser screenshot.
PNG=b'\x89PNG\r\n\x1a\n'+b'\x00\x00\x00\x0dIHDR'+struct.pack('>II',1024,768)+b'\x08\x02\x00\x00\x00'+b'\0'*4


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/'dqr.sqlite3'
        self.store=Store(self.db,'http://127.0.0.1:12345'); self.av=self.store.availability;self.engine=self.store.browser
        self.av.create('Site','example.com',True)
    def tearDown(self): self.tmp.cleanup()

    def test_destination_boundary(self):
        self.assertEqual(request_target('example.com','https://EXAMPLE.com/assets/a.js?v=1'),'/assets/a.js?v=1')
        for url in ['http://example.com/','https://example.com:443/','https://127.0.0.1/','https://example.com.evil.com/','https://example.com@evil.com/','https://evil.com/','https://example.com//evil.com','https://example.com/a#x','https://example.com/\r\nx','file:///etc/passwd','https://example.com\\@evil.com/']:
            with self.subTest(url=url),self.assertRaises(ValueError):request_target('example.com',url)
        with patch('browser_engine.subprocess.run') as sub:
            self.assertEqual(broker_fetch('example.com','https://127.0.0.1/',999999999),{'error':'ORIGIN_BLOCKED'});sub.assert_not_called()

    def test_broker_pins_and_blocks_redirect_and_large_body(self):
        with patch('browser_fetch.public_ipv4',return_value='8.8.8.8') as dns,patch('browser_fetch.PinnedHTTPS') as tls:
            conn=tls.return_value; r=conn.getresponse.return_value.__enter__.return_value;r.status=200
            r.getheader.side_effect=lambda k,d=None: {'content-type':'text/html','Set-Cookie':'secret'}.get(k,d)
            r.read.return_value=b'<html></html>'
            result=fetch('example.com','https://example.com/')
            dns.assert_called_once_with('example.com');tls.assert_called_once_with('example.com','8.8.8.8')
            self.assertEqual(conn.request.call_args.args[:2],('GET','/'));self.assertNotIn('Cookie',conn.request.call_args.kwargs['headers'])
            self.assertEqual(result['headers'],{'content-type':'text/html'});self.assertEqual(base64.b64decode(result['body']),b'<html></html>')
            r.status=302; self.assertEqual(fetch('example.com','https://example.com/'),{'error':'REDIRECT_BLOCKED'})
            r.status=200;r.read.return_value=b'a'*(MAX_BODY+1);self.assertEqual(fetch('example.com','https://example.com/'),{'error':'RESOURCE_LIMIT'})
        with patch('browser_fetch.public_ipv4',side_effect=ValueError('private')),patch('browser_fetch.PinnedHTTPS') as tls:
            with self.assertRaises(ValueError):fetch('example.com','https://example.com/')
            tls.assert_not_called()

    def test_container_isolation(self):
        with patch.dict(os.environ,{'DQR_BROWSER_SECCOMP':'/tmp/profile.json'}):cmd=docker_command('dqr-browser-test','example.com')
        for token in ['--network=none','--read-only','--cap-drop=ALL','--user=pwuser','--security-opt=no-new-privileges','--pull=never','--init','--memory=768m','--pids-limit=128']:
            self.assertIn(token,cmd)
        self.assertFalse(any(x.startswith(('--privileged','--volume','--mount','--network=host','--ipc=host')) for x in cmd))
        self.assertEqual(cmd[-2:],['dqr-browser:0.14','example.com'])

    def test_classification_and_screenshot(self):
        good={**SAMPLE,'screenshot':base64.b64encode(PNG).decode()}
        self.assertEqual(normalize_result(good)[0],'RENDERED')
        self.assertEqual(normalize_result({**good,'blocked':1})[0],'PARTIAL')
        self.assertEqual(normalize_result({**good,'screenshot':'bad'})[0],'PARTIAL')
        self.assertEqual(normalize_result({**good,'http':500,'navigation':False})[0],'FAILED')
        self.assertEqual(normalize_result({**good,'http':None,'navigation':False})[0],'INCONCLUSIVE')
        with self.assertRaises(ValueError):normalize_result({**good,'requests':-1})

    def test_default_disabled_confirmation_and_active_monitor(self):
        with patch.dict(os.environ,{'DQR_BROWSER_ENABLED':'0'}),patch('browser_engine.execute') as runner:
            with self.assertRaises(ValueError):self.engine.run('example.com',True)
            runner.assert_not_called()
        with patch('browser_engine.available',return_value=True),patch('browser_engine.execute') as runner:
            for v in (False,1,'true',None):
                with self.assertRaises(ValueError):self.engine.run('example.com',v)
            with self.assertRaises(ValueError):self.engine.run('unknown.com',True)
            self.av.set_state('example.com','PAUSED')
            with self.assertRaises(ValueError):self.engine.run('example.com',True)
            runner.assert_not_called()

    def test_persistence_cooldown_and_pause_during_run(self):
        self.av.create('Other','other.com',True)
        with patch('browser_engine.available',return_value=True),patch('browser_engine.execute',return_value=('RENDERED',SAMPLE,PNG)) as runner:
            rid=self.engine.run('example.com',True)['id']
            with self.assertRaises(ValueError): self.engine.run('example.com',True)
            runner.assert_called_once()
            other=BrowserEngine(self.av);self.assertEqual(other.screenshot(rid),PNG);self.assertEqual(other.snapshot()['runs'][0]['host'],'example.com')
            def pause(host, authorized):
                self.assertTrue(authorized());self.av.set_state(host,'PAUSED');self.assertFalse(authorized());return 'RENDERED',SAMPLE,PNG
            runner.side_effect=pause
            result=self.engine.run('other.com',True);self.assertEqual(result['status'],'INCONCLUSIVE')
            with self.assertRaises(KeyError):self.engine.screenshot(result['id'])
        self.assertEqual(len(self.av.snapshot()['runs']),0)

    def test_worker_protocol_over_real_pipes(self):
        script="""import json,sys
print(json.dumps({'type':'fetch','url':'https://127.0.0.1/'}),flush=True)
assert json.loads(sys.stdin.readline())=={'error':'ORIGIN_BLOCKED'}
print(json.dumps({'type':'result','http':None,'navigation':False,'body_present':False,'requests':1,'blocked':1,'failed':0,'http_errors':0,'js_errors':0,'screenshot':None}),flush=True)
"""
        with patch('browser_engine.docker_command',return_value=[sys.executable,'-c',script]),patch('browser_engine.subprocess.run') as cleanup:
            state,evidence,png=execute('example.com',lambda:True)
            self.assertEqual(state,'INCONCLUSIVE');self.assertEqual(evidence['blocked'],1);self.assertIsNone(png)
            self.assertEqual(cleanup.call_count,1);self.assertEqual(cleanup.call_args.args[0][:3],['docker','rm','-f'])

    def test_api_contract(self):
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as srv:
            srv.store=self.store;thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{srv.server_port}';op=build_opener(ProxyHandler({}))
            def req(path,body=None,origin=None):
                headers={'Content-Type':'application/json'} if body is not None else {}
                if origin:headers['Origin']=origin
                return op.open(Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers=headers),timeout=5)
            try:
                with req('/api/availability') as r:self.assertEqual(json.load(r)['browser']['runs'],[])
                with self.assertRaises(HTTPError) as err:req('/api/browser/run',{'host':'example.com','confirmed':True},'https://evil.example')
                self.assertEqual(err.exception.code,403)
                with patch('browser_engine.available',return_value=True),patch('browser_engine.execute',return_value=('RENDERED',SAMPLE,PNG)):
                    with req('/api/browser/run',{'host':'example.com','confirmed':True}) as r:rid=json.load(r)['id']
                with req(f'/api/browser/{rid}/screenshot') as r:self.assertEqual(r.headers.get_content_type(),'image/png');self.assertEqual(r.read(),PNG)
                with self.assertRaises(HTTPError) as err:req('/api/browser/999/screenshot')
                self.assertEqual(err.exception.code,404)
            finally:srv.shutdown();thread.join()

if __name__=='__main__':unittest.main()
