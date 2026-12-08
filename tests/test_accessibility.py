import base64, copy, json, tempfile, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from accessibility import normalize_audit, AXE_VERSION
from browser_engine import normalize_result
from server import Store, connect
from reports import report_data, pdf_report


def sample():
    return {'state':'SCANNED','version':AXE_VERSION,'totals':{'violations':1,'incomplete':1,'passes':10,'inapplicable':20},
            'violations':[{'id':'image-alt','impact':'critical','help':'Images need alternatives','nodes':2,'targets':['img#logo'],'criteria':['wcag111'],'html':'SECRET'}],
            'incomplete':[{'id':'color-contrast','impact':'serious','help':'Check contrast','nodes':1,'targets':['.title'],'criteria':['wcag143']}], 'secret':'SECRET'}


class AccessibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'test.sqlite3'; self.av=Store(self.db,'http://127.0.0.1:12345').availability
        self.av.create('A','example.com',True);self.av.create('B','example.net',True)
        self.now=datetime.now(timezone.utc).replace(microsecond=0)

    def insert(self, host, offset, evidence, status='RENDERED'):
        with connect(self.db) as c:
            return c.execute('INSERT INTO browser_runs(host,created_at,status,evidence,screenshot) VALUES (?,?,?,?,NULL)',(host,(self.now+timedelta(seconds=offset)).isoformat(),status,json.dumps(evidence))).lastrowid

    def test_valid_and_partial_and_missing(self):
        a=normalize_audit(sample(),True)
        self.assertEqual(a['state'],'SCANNED');self.assertEqual(a['totals']['violations'],1)
        self.assertNotIn('SECRET',json.dumps(a));self.assertEqual(a['violations'][0]['nodes'],2)
        self.assertEqual(normalize_audit(sample(),False)['state'],'PARTIAL')
        self.assertEqual(normalize_audit(None,False)['state'],'NOT_RUN')
        self.assertEqual(normalize_audit({'state':'INCONCLUSIVE'},False)['state'],'INCONCLUSIVE')

    def test_invalid_contract(self):
        for change in ('version','count','negative','bool','id','impact','targets','criteria','nodes','empty'):
            a=sample()
            if change=='version':a['version']='old'
            if change=='count':a['totals']['violations']=2
            if change=='negative':a['totals']['passes']=-1
            if change=='bool':a['totals']['passes']=True
            if change=='id':a['violations'][0]['id']='<script>'
            if change=='impact':a['violations'][0]['impact']=[]
            if change=='targets':a['violations'][0]['targets']=['a']*4
            if change=='criteria':a['violations'][0]['criteria']=['x']
            if change=='nodes':a['violations'][0]['nodes']=0
            if change=='empty':a['totals']=dict.fromkeys(a['totals'],0);a['violations']=[];a['incomplete']=[]
            with self.subTest(change=change):self.assertEqual(normalize_audit(a,True),{'state':'INCONCLUSIVE','reason':'INVALID_SCAN_EVIDENCE'})

    def test_bounded_selectors_and_truncation(self):
        a=sample();a['violations'][0]['targets']=['x'*200+'\x00'];a['violations'][0]['help']='x'*300
        b=normalize_audit(a,True);self.assertEqual(len(b['violations'][0]['targets'][0]),160);self.assertEqual(len(b['violations'][0]['help']),240)
        a['totals']['violations']=31;a['violations']=[{**a['violations'][0],'id':f'rule-{i}'} for i in range(30)]
        b=normalize_audit(a,True);self.assertEqual(len(b['violations']),30);self.assertEqual(b['totals']['violations'],31)

    def test_worker_result_respects_rendering(self):
        a={'http':200,'navigation':True,'body_present':True,'requests':2,'blocked':1,'failed':0,'http_errors':0,'js_errors':0,'screenshot':None,'accessibility':sample()}
        self.assertEqual(normalize_result(a)[1]['accessibility']['state'],'PARTIAL')
        a['navigation']=False;self.assertEqual(normalize_result(a)[1]['accessibility']['state'],'NOT_RUN')
        a['navigation']=True;a['body_present']=False;self.assertEqual(normalize_result(a)[1]['accessibility']['state'],'NOT_RUN')

    def test_report_scope_latest_and_historical(self):
        self.insert('example.net',-1,{'accessibility':normalize_audit(sample(),True)})
        self.insert('example.com',1,{'accessibility':normalize_audit(sample(),True)})
        self.insert('example.com',-3601,{'accessibility':normalize_audit(sample(),True)})
        self.assertIsNone(report_data(self.av,'example.com',1,self.now)['accessibility'])
        first=self.insert('example.com',-20,{'accessibility':normalize_audit(sample(),False)},'PARTIAL')
        d=report_data(self.av,'example.com',1,self.now);self.assertEqual(d['accessibility']['run_id'],first);self.assertEqual(d['accessibility']['state'],'PARTIAL')
        self.assertNotIn('SECRET',json.dumps(d));self.assertTrue(pdf_report(d).startswith(b'%PDF'))
        recent=self.insert('example.com',-10,{},'INCONCLUSIVE');d=report_data(self.av,'example.com',1,self.now)
        self.assertEqual(d['accessibility']['run_id'],recent);self.assertEqual(d['accessibility']['state'],'NOT_RUN');self.assertNotIn('totals',d['accessibility'])

    def test_zero_violations_is_scan_not_certification(self):
        a=sample();a['totals']['violations']=0;a['violations']=[]
        b=normalize_audit(a,True);self.assertEqual(b['state'],'SCANNED');self.assertEqual(b['totals']['violations'],0)

if __name__=='__main__':unittest.main()
