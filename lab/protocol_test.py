"""HTTP protocol-level test on the synthetic loopback service, not browser validation."""
import json, secrets, threading, unittest
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from lab import LabServer, EXPECTED

def probe(base,mode):
    token='DQR-LAB-'+secrets.token_hex(8)
    out={'scenario':mode,'page_loaded':False,'submission_confirmed':False,'receipt_count':None}
    try:
        with urlopen(f'{base}/?mode={mode}',timeout=2) as r: out['page_loaded']=r.status==200 and b'<form' in r.read()
        if not out['page_loaded']: return dict(out,status='INCONCLUSIVE')
        req=Request(f'{base}/submit?mode={mode}',data=urlencode({'test_id':token}).encode())
        try:
            with urlopen(req,timeout=2) as r: out['submission_confirmed']=r.status==200 and b'Envio confirmado' in r.read()
        except HTTPError as e:
            if e.code==422: return dict(out,status='SUBMISSION_REJECTED')
            return dict(out,status='INCONCLUSIVE')
        if not out['submission_confirmed']: return dict(out,status='INCONCLUSIVE')
        with urlopen(f'{base}/receipts?mode={mode}',timeout=2) as r: ids=json.load(r)['ids']
        count=ids.count(token); out['receipt_count']=count
        return dict(out,status='DELIVERED' if count==1 else 'DUPLICATE_DELIVERY' if count>1 else 'DELIVERY_NOT_OBSERVED')
    except (OSError,ValueError,KeyError): return dict(out,status='INCONCLUSIVE')

class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=LabServer(); cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True); cls.thread.start(); cls.base=f'http://127.0.0.1:{cls.server.server_port}'
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()
    def verify(self,mode):
        r=probe(self.base,mode); print(json.dumps(r,ensure_ascii=False)); self.assertTrue(r['page_loaded']); self.assertEqual(r['status'],EXPECTED[mode]); self.assertEqual(r['submission_confirmed'],mode!='form_rejected')
    def test_healthy(self): self.verify('healthy')
    def test_silent_drop(self): self.verify('silent_drop')
    def test_wrong_id(self): self.verify('wrong_id')
    def test_rejected(self): self.verify('form_rejected')
    def test_unavailable(self): self.verify('destination_unavailable')
    def test_duplicate(self): self.verify('duplicate')
if __name__=='__main__': unittest.main(verbosity=2)
