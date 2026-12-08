"""Opt-in local browser diagnostics. No browser network, secrets or host mounts."""
import base64
import binascii
import json
import os
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from availability import hostname
from browser_fetch import request_target
from accessibility import normalize_audit
from conversion import checks_for, normalize_checks

ROOT = Path(__file__).resolve().parent
IMAGE = 'dqr-browser:0.14'
MAX_RUNS = 100
MAX_WIRE = 3_000_000
COUNTERS = ('requests','blocked','failed','http_errors','js_errors')


def initialize(c):
    c.execute('''CREATE TABLE IF NOT EXISTS browser_runs (
        id INTEGER PRIMARY KEY, host TEXT NOT NULL REFERENCES availability_monitors(host),
        created_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('RENDERED','PARTIAL','FAILED','INCONCLUSIVE')),
        evidence TEXT NOT NULL, screenshot BLOB)''')
    c.execute('CREATE INDEX IF NOT EXISTS browser_runs_host ON browser_runs(host,id DESC)')


def available():
    profile = os.environ.get('DQR_BROWSER_SECCOMP')
    return os.environ.get('DQR_BROWSER_ENABLED') == '1' and shutil.which('docker') is not None and bool(profile and Path(profile).is_file())


def docker_command(name, host, checks=()):
    cmd = ['docker','run','--rm','--init','-i','--name',name,'--pull=never','--network=none','--ipc=private',
           '--cap-drop=ALL','--security-opt=no-new-privileges','--read-only','--user=pwuser',
           '--memory=768m','--cpus=1','--pids-limit=128','--shm-size=128m',
           '--tmpfs=/tmp:rw,nosuid,nodev,size=256m,mode=1777','--env=HOME=/tmp']
    profile = os.environ.get('DQR_BROWSER_SECCOMP')
    if profile:
        cmd += ['--security-opt=seccomp='+str(Path(profile).resolve())]
    return cmd + [IMAGE, host] + ([json.dumps(list(checks),ensure_ascii=True)] if checks else [])


def write_line(fd, obj, deadline):
    data = memoryview((json.dumps(obj, ensure_ascii=True)+'\n').encode())
    while data:
        left = deadline-time.monotonic()
        if left <= 0 or not select.select([], [fd], [], left)[1]:
            raise TimeoutError
        try: n = os.write(fd, data)
        except BlockingIOError: continue
        if n <= 0: raise OSError('Pipe closed')
        data = data[n:]


def read_line(fd, buf, deadline):
    while b'\n' not in buf:
        if len(buf) >= MAX_WIRE: raise ValueError('Output limit')
        left = deadline-time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]: raise TimeoutError
        chunk = os.read(fd, min(65536, MAX_WIRE-len(buf)))
        if not chunk: raise EOFError
        buf.extend(chunk)
    i=buf.index(10)
    raw=bytes(buf[:i]); del buf[:i+1]
    return json.loads(raw)


def broker_fetch(host, url, deadline):
    try: request_target(host,url)
    except (ValueError, TypeError): return {'error':'ORIGIN_BLOCKED'}
    left=deadline-time.monotonic()
    if left <= 0: return {'error':'BUDGET'}
    try:
        p=subprocess.run([sys.executable,'-I',str(ROOT/'browser_fetch.py'),host,url],capture_output=True,timeout=min(6,left),check=True)
        if len(p.stdout)>MAX_WIRE: return {'error':'RESOURCE_LIMIT'}
        response=json.loads(p.stdout)
        return response if isinstance(response,dict) else {'error':'FETCH_FAILED'}
    except (OSError, subprocess.SubprocessError, ValueError): return {'error':'FETCH_FAILED'}


def normalize_result(value, checks=()):
    if not isinstance(value,dict): raise ValueError('Invalid result')
    out={k:value.get(k) for k in COUNTERS}
    if any(type(v) is not int or not 0<=v<=100000 for v in out.values()): raise ValueError('Invalid counters')
    http=value.get('http')
    if http is not None and (type(http) is not int or not 200<=http<=599): raise ValueError('Invalid HTTP')
    nav=value.get('navigation') is True and http is not None and 200<=http<300
    body=value.get('body_present') is True
    png=None; encoded=value.get('screenshot')
    if isinstance(encoded,str) and len(encoded)<=2_000_000:
        try:
            raw=base64.b64decode(encoded,validate=True)
            if len(raw)>=33 and len(raw)<=1_500_000 and raw.startswith(b'\x89PNG\r\n\x1a\n') and raw[12:16]==b'IHDR' and struct.unpack('>II',raw[16:24])==(1024,768): png=raw
        except (ValueError,binascii.Error): pass
    out.update(http=http,body_present=body,reason=None)
    if not nav: state='FAILED' if http is not None and http>=400 else 'INCONCLUSIVE'
    elif not body or not png or any(out[k] for k in ('blocked','failed','http_errors','js_errors')): state='PARTIAL'
    else: state='RENDERED'
    out['accessibility'] = normalize_audit(value.get('accessibility'), state == 'RENDERED') if nav and body else normalize_audit(None,False)
    if checks:
        out['functional_checks']=normalize_checks(value.get('functional_checks'),checks,state=='RENDERED')
    return state,out,png


def execute(host, authorized, checks=()):
    name='dqr-browser-'+uuid.uuid4().hex
    deadline=time.monotonic()+60
    proc=None; count=0; wire_bytes=0
    try:
        proc=subprocess.Popen(docker_command(name,host,checks) if checks else docker_command(name,host),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0)
        os.set_blocking(proc.stdin.fileno(),False)
        buf=bytearray()
        while True:
            msg=read_line(proc.stdout.fileno(),buf,deadline)
            if not isinstance(msg,dict): raise ValueError('Invalid protocol')
            if msg.get('type')=='fetch':
                count+=1
                if count>60 or wire_bytes+MAX_WIRE>16_000_000 or not authorized(): response={'error':'BUDGET'}
                else: response=broker_fetch(host,msg.get('url'),deadline)
                wire_bytes+=len(response.get('body',''))
                if wire_bytes>16_000_000: response={'error':'BUDGET'}
                write_line(proc.stdin.fileno(),response,deadline)
            elif msg.get('type')=='result':
                result=normalize_result(msg,checks)
                return result
            else: break
    except (OSError,ValueError,EOFError,TimeoutError,subprocess.SubprocessError): pass
    finally:
        if proc is not None:
            # No detached container after a timeout; name is generated locally.
            try: subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
            except (OSError,subprocess.SubprocessError): pass
            if proc.poll() is None: proc.kill()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: pass
            proc.stdin.close(); proc.stdout.close()
    return 'INCONCLUSIVE',{'reason':'BROWSER_UNAVAILABLE_OR_TIMEOUT'},None


class BrowserEngine:
    def __init__(self, availability):
        self.av=availability; self.lock=threading.Lock()
        with self.av.connect(self.av.db) as c: initialize(c)

    def authorized(self, host):
        with self.av.connect(self.av.db) as c:
            row=c.execute("SELECT 1 FROM availability_monitors WHERE host=? AND state='ACTIVE' AND authorized_at IS NOT NULL",(host,)).fetchone()
            return row is not None

    def snapshot(self):
        with self.av.connect(self.av.db) as c:
            rows=[dict(r) for r in c.execute('SELECT id,host,created_at,status,evidence,screenshot IS NOT NULL AS has_screenshot FROM browser_runs ORDER BY id DESC LIMIT 100')]
        for r in rows: r['evidence']=json.loads(r['evidence'])
        return {'enabled':available(),'runs':rows,'limit':MAX_RUNS}

    def run(self, host, confirm):
        host=hostname(host)
        if confirm is not True: raise ValueError('Confirme a autorização de renderização.')
        if not available(): raise ValueError('Worker desabilitado. Configure a imagem Docker conforme README.')
        if not self.lock.acquire(blocking=False): raise ValueError('Outra renderização está em andamento.')
        try:
            if not self.authorized(host): raise ValueError('Monitor não autorizado ou inativo.')
            with self.av.connect(self.av.db) as c:
                if c.execute('SELECT count(*) FROM browser_runs').fetchone()[0]>=MAX_RUNS: raise ValueError('Limite de 100 renderizações atingido.')
                prior=c.execute('SELECT created_at FROM browser_runs WHERE host=? ORDER BY id DESC LIMIT 1',(host,)).fetchone()
                if prior and (datetime.now(timezone.utc)-datetime.fromisoformat(prior[0])).total_seconds()<60: raise ValueError('Aguarde 60 segundos entre renderizações do mesmo domínio.')
                checks=checks_for(c,host)
            status,evidence,png=execute(host,lambda:self.authorized(host),checks) if checks else execute(host,lambda:self.authorized(host))
            if checks and 'functional_checks' not in evidence: evidence['functional_checks']=normalize_checks(None,checks,False)
            with self.av.connect(self.av.db) as c:
                c.execute('BEGIN IMMEDIATE')
                # A pause during execution prevents new broker requests and evidence is not treated as healthy.
                if not c.execute("SELECT 1 FROM availability_monitors WHERE host=? AND state='ACTIVE'",(host,)).fetchone(): status,evidence,png='INCONCLUSIVE',{'reason':'MONITOR_INACTIVE'},None
                rid=c.execute('INSERT INTO browser_runs(host,created_at,status,evidence,screenshot) VALUES (?,?,?,?,?)',(host,datetime.now(timezone.utc).isoformat(timespec='seconds'),status,json.dumps(evidence),png)).lastrowid
            return {'id':rid,'status':status}
        finally: self.lock.release()

    def screenshot(self, rid):
        with self.av.connect(self.av.db) as c:
            r=c.execute('SELECT screenshot FROM browser_runs WHERE id=?',(rid,)).fetchone()
        if not r or r[0] is None: raise KeyError('Sem screenshot')
        return bytes(r[0])
