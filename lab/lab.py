"""Local-only demonstration of browser-to-destination correlation. Not a SaaS."""
import json, secrets, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
from urllib.request import urlopen

MODES = ('healthy', 'silent_drop', 'wrong_id', 'form_rejected', 'destination_unavailable', 'duplicate')
EXPECTED = {'healthy':'DELIVERED','silent_drop':'DELIVERY_NOT_OBSERVED','wrong_id':'DELIVERY_NOT_OBSERVED','form_rejected':'SUBMISSION_REJECTED','destination_unavailable':'INCONCLUSIVE','duplicate':'DUPLICATE_DELIVERY'}
class LabServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1',0), Handler)
        self.receipts = {}; self.lock = threading.Lock()
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def respond(self, status, payload, content_type='application/json'):
        body = payload.encode() if isinstance(payload,str) else json.dumps(payload).encode()
        self.send_response(status); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        u=urlsplit(self.path); q=parse_qs(u.query); mode=q.get('mode',[''])[0]
        if mode not in MODES: return self.respond(400,{'error':'mode'})
        if u.path=='/':
            return self.respond(200, f'''<!doctype html><html lang="pt-BR"><title>Laboratório DQR</title><h1>Formulário sintético local</h1><form action="/submit?mode={mode}" method="post"><label>Identificador de teste<input name="test_id" required></label><button type="submit">Enviar teste</button></form></html>''','text/html; charset=utf-8')
        if u.path=='/receipts':
            if mode=='destination_unavailable': return self.respond(503,{'error':'destination unavailable'})
            with self.server.lock: receipts=list(self.server.receipts.get(mode,[]))
            token=q.get('test_id',[''])[0]
            if token: receipts=[r for r in receipts if r==token]
            return self.respond(200,{'ids':receipts})
        return self.respond(404,{})
    def do_POST(self):
        u=urlsplit(self.path); mode=parse_qs(u.query).get('mode',[''])[0]
        if u.path!='/submit' or mode not in MODES: return self.respond(404,{})
        n=int(self.headers.get('Content-Length','0'))
        if not 0<n<=1024: return self.respond(400,{})
        test_id=parse_qs(self.rfile.read(n).decode()).get('test_id',[''])[0]
        if not test_id.startswith('DQR-LAB-'): return self.respond(400,{})
        if mode=='form_rejected': return self.respond(422,'<h1>Envio rejeitado</h1>','text/html; charset=utf-8')
        if mode in ('healthy','wrong_id','duplicate'):
            with self.server.lock:
                self.server.receipts.setdefault(mode,[]).extend([test_id+'-wrong'] if mode=='wrong_id' else [test_id]*(2 if mode=='duplicate' else 1))
        return self.respond(200,'<h1>Envio confirmado</h1>','text/html; charset=utf-8')

def run_case(browser,base,mode):
    test_id='DQR-LAB-'+secrets.token_hex(8)
    start=time.monotonic(); result={'scenario':mode,'test_id':test_id,'page_loaded':False,'submission_confirmed':False,'receipt_count':None}
    context=browser.new_context()
    try:
        page=context.new_page(); response=page.goto(f'{base}/?mode={mode}',timeout=5000); result['page_loaded']=response.ok
        page.locator('[name=test_id]').fill(test_id)
        with page.expect_navigation(timeout=5000) as nav: page.get_by_role('button',name='Enviar teste').click()
        response=nav.value; result['submission_http']=response.status
        result['submission_confirmed']=response.ok and page.get_by_role('heading',name='Envio confirmado').count()==1
        if not result['submission_confirmed']: result['status']='SUBMISSION_REJECTED'
        else:
            try:
                with urlopen(f'{base}/receipts?mode={mode}',timeout=2) as r: ids=json.load(r)['ids']
                count=ids.count(test_id); result['receipt_count']=count
                result['status']='DELIVERED' if count==1 else 'DUPLICATE_DELIVERY' if count>1 else 'DELIVERY_NOT_OBSERVED'
            except (OSError,ValueError,KeyError): result['status']='INCONCLUSIVE'
    except Exception as exc:
        result['status']='INCONCLUSIVE'; result['error_type']=type(exc).__name__; result['error']=str(exc)
    finally: context.close()
    result['elapsed_ms']=round((time.monotonic()-start)*1000); result['expected']=EXPECTED[mode]; result['pass']=result['page_loaded'] and result['status']==EXPECTED[mode] and result['submission_confirmed']==(mode!='form_rejected')
    return result

def main():
    from playwright.sync_api import sync_playwright
    import argparse, shutil
    parser=argparse.ArgumentParser(); parser.add_argument('--chromium',default=shutil.which('chromium') or shutil.which('chromium-browser')); args=parser.parse_args()
    server=LabServer(); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start(); base=f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=args.chromium,headless=True)
            try: results=[run_case(browser,base,mode) for mode in MODES]
            finally: browser.close()
    finally: server.shutdown(); server.server_close(); thread.join()
    print(json.dumps({'environment':'local synthetic mock','passed':sum(r['pass'] for r in results),'total':len(results),'results':results},indent=2,ensure_ascii=False))
    return 0 if all(r['pass'] for r in results) else 1
if __name__=='__main__': raise SystemExit(main())
