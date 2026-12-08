"""Local instance authentication. One independent database and key per organization."""
import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
import struct
from credential_vault import seal, unseal

ROLES=('ADMIN','OPERATOR','VIEWER')
USERNAME=re.compile(r'[a-z0-9][a-z0-9_.-]{2,39}')
TOKEN=re.compile(r'[A-Za-z0-9_-]{43}')
IDLE=1800
ABSOLUTE=28800
WINDOW=300
MAX_ATTEMPTS=10


def initialize(c):
    c.execute('''CREATE TABLE IF NOT EXISTS auth_users (
      username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('ADMIN','OPERATOR','VIEWER')),
      salt BLOB NOT NULL, verifier BLOB NOT NULL, totp BLOB, last_totp INTEGER NOT NULL DEFAULT -1,
      active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)))''')
    c.execute('''CREATE TABLE IF NOT EXISTS auth_sessions (
      digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES auth_users(username),
      csrf TEXT NOT NULL, created INTEGER NOT NULL, seen INTEGER NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS auth_audit (
      id INTEGER PRIMARY KEY, created INTEGER NOT NULL, actor TEXT NOT NULL,
      action TEXT NOT NULL, result INTEGER NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS auth_login_limit (
      slot INTEGER PRIMARY KEY, attempts INTEGER NOT NULL)''')
    c.execute('CREATE INDEX IF NOT EXISTS auth_sessions_user ON auth_sessions(username)')
    # A portal account is permanently scoped; never convert it into an internal VIEWER.
    c.execute("""CREATE TABLE IF NOT EXISTS portal_accounts (
        username TEXT PRIMARY KEY REFERENCES auth_users(username),
        client_id INTEGER NOT NULL REFERENCES portfolio_clients(id))""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS portal_account_no_delete BEFORE DELETE ON portal_accounts
        BEGIN SELECT RAISE(ABORT,'Portal account scope is permanent'); END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS portal_account_no_update BEFORE UPDATE ON portal_accounts
        BEGIN SELECT RAISE(ABORT,'Portal account scope is permanent'); END""")


def password_hash(password,salt):
    return hashlib.scrypt(password.encode('utf-8'),salt=salt,n=32768,r=8,p=1,maxmem=64*1024*1024,dklen=32)


def valid_password(password):
    try: return isinstance(password,str) and 12<=len(password)<=128 and len(password.encode('utf-8'))<=512
    except UnicodeError: return False


def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii')


def totp(secret,step):
    mac=hmac.new(base64.b32decode(secret),struct.pack('>Q',step),hashlib.sha1).digest()
    offset=mac[-1]&15
    return f'{(int.from_bytes(mac[offset:offset+4],"big")&0x7fffffff)%1000000:06d}'


def matching_step(secret,code,now,last=-1):
    if not isinstance(code,str) or not re.fullmatch('[0-9]{6}',code): return None
    for step in range(max(0,now//30-1),now//30+2):
        if step>last and hmac.compare_digest(totp(secret,step),code): return step
    return None


def digest(token): return hashlib.sha256(token.encode('ascii')).hexdigest()


class Auth:
    def __init__(self,db,connect):
        self.db,self.connect=db,connect
        self.login_lock=threading.Lock()
        with connect(db) as c: initialize(c)

    def audit(self,actor,action,result):
        with self.connect(self.db) as c:
            c.execute('INSERT INTO auth_audit(created,actor,action,result) VALUES (?,?,?,?)',(int(time.time()),actor,action,result))

    def create_user(self,username,password,role,secret=None,*,client_id=None,actor="LOCAL_CLI"):
        if not isinstance(username,str) or not USERNAME.fullmatch(username): raise ValueError('Usuário: 3 a 40 caracteres minúsculos, números, ponto, hífen ou sublinhado.')
        if role not in ROLES or not valid_password(password): raise ValueError('Papel inválido ou senha fora do intervalo de 12 a 128 caracteres.')
        salt=secrets.token_bytes(16); verifier=password_hash(password,salt)
        encrypted=None
        with self.connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM auth_users WHERE username=?',(username,)).fetchone(): raise ValueError('Usuário já existente.')
            if c.execute('SELECT count(*) FROM auth_users').fetchone()[0]>=50: raise ValueError('Limite de usuários desta instância.')
            if secret is not None:
                if not isinstance(secret,str) or not re.fullmatch('[A-Z2-7]{32}',secret): raise ValueError('Segredo MFA inválido.')
                encrypted=seal(self.db,'auth:'+username,'totp',1,{'secret':secret},create=True)
            if client_id is not None:
                if role!='VIEWER' or type(client_id) is not int or client_id<1 or not c.execute('SELECT 1 FROM portfolio_clients WHERE id=? AND archived=0',(client_id,)).fetchone():
                    raise ValueError('Cliente ativo e papel de consulta obrigatórios.')
            c.execute('INSERT INTO auth_users(username,role,salt,verifier,totp) VALUES (?,?,?,?,?)',(username,role,salt,verifier,encrypted))
            if client_id is not None:
                c.execute('INSERT INTO portal_accounts(username,client_id) VALUES (?,?)',(username,client_id))
            c.execute('INSERT INTO auth_audit(created,actor,action,result) VALUES (?,?,?,?)',(int(time.time()),actor,'CREATE_PORTAL_ACCOUNT' if client_id is not None else 'CREATE_USER',201))

    def reset_password(self,username,password):
        if not valid_password(password): raise ValueError('Senha de 12 a 128 caracteres obrigatória.')
        salt=secrets.token_bytes(16); verifier=password_hash(password,salt)
        with self.connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('UPDATE auth_users SET salt=?,verifier=? WHERE username=?',(salt,verifier,username)).rowcount: raise ValueError('Usuário inexistente.')
            c.execute('DELETE FROM auth_sessions WHERE username=?',(username,))
            c.execute('INSERT INTO auth_audit(created,actor,action,result) VALUES (?,?,?,?)',(int(time.time()),'LOCAL_CLI','RESET_PASSWORD',200))

    def login(self,username,password,code,now=None):
        now=int(time.time()) if now is None else now
        if not self.login_lock.acquire(blocking=False): return 429,None
        try:
            with self.connect(self.db) as c:
                c.execute('BEGIN IMMEDIATE')
                slot=now//WINDOW
                c.execute('DELETE FROM auth_login_limit WHERE slot<?',(slot,))
                n=c.execute('SELECT attempts FROM auth_login_limit WHERE slot=?',(slot,)).fetchone()
                if n and n[0]>=MAX_ATTEMPTS: return 429,None
                c.execute('INSERT INTO auth_login_limit VALUES (?,1) ON CONFLICT(slot) DO UPDATE SET attempts=attempts+1',(slot,))
                row=c.execute('SELECT * FROM auth_users WHERE username=? AND active=1',(username,)).fetchone() if isinstance(username,str) and USERNAME.fullmatch(username) else None
                well=valid_password(password)
                candidate=password_hash(password if well else 'invalid-password',row['salt'] if row else b'\0'*16)
                ok=bool(row and well and hmac.compare_digest(candidate,row['verifier']))
                step=None
                if ok and row['totp'] is not None:
                    data=unseal(self.db,{'host':'auth:'+username,'channel':'totp','revision':1,'ciphertext':row['totp']})
                    step=matching_step(data['secret'],code,now,row['last_totp']) if data else None
                    ok=step is not None
                if not ok:
                    c.execute('INSERT INTO auth_audit(created,actor,action,result) VALUES (?,?,?,?)',(now,'ANONYMOUS','LOGIN',401))
                    return 401,None
                if step is not None: c.execute('UPDATE auth_users SET last_totp=? WHERE username=?',(step,username))
                c.execute('DELETE FROM auth_sessions WHERE created<=? OR seen<=?',(now-ABSOLUTE,now-IDLE))
                c.execute('DELETE FROM auth_sessions WHERE username=? AND digest NOT IN (SELECT digest FROM auth_sessions WHERE username=? ORDER BY created DESC,rowid DESC LIMIT 4)',(username,username))
                token=secrets.token_urlsafe(32); csrf=secrets.token_urlsafe(32)
                c.execute('INSERT INTO auth_sessions VALUES (?,?,?,?,?)',(digest(token),username,csrf,now,now))
                c.execute('INSERT INTO auth_audit(created,actor,action,result) VALUES (?,?,?,?)',(now,username,'LOGIN',200))
                return 200,token
        finally: self.login_lock.release()

    def session(self,token,now=None):
        if not isinstance(token,str) or not TOKEN.fullmatch(token): return None
        now=int(time.time()) if now is None else now
        with self.connect(self.db) as c:
            row=c.execute('''SELECT s.*,u.role,u.totp IS NOT NULL AS mfa,p.client_id FROM auth_sessions s JOIN auth_users u ON u.username=s.username LEFT JOIN portal_accounts p ON p.username=u.username WHERE digest=? AND u.active=1''',(digest(token),)).fetchone()
            if not row or row['created']>now or row['seen']>now or now-row['created']>=ABSOLUTE or now-row['seen']>=IDLE: return None
            # Background polling must not create a write on every request.
            if now-row['seen']>=60: c.execute('UPDATE auth_sessions SET seen=? WHERE digest=?',(now,row['digest']))
            return {'username':row['username'],'role':'VIEWER' if row['client_id'] is not None else row['role'],'csrf':row['csrf'],'mfa':bool(row['mfa']),'client_id':row['client_id']}

    def logout(self,token):
        if isinstance(token,str) and TOKEN.fullmatch(token):
            with self.connect(self.db) as c: c.execute('DELETE FROM auth_sessions WHERE digest=?',(digest(token),))

    def recent_audit(self):
        with self.connect(self.db) as c: return [dict(r) for r in c.execute('SELECT * FROM auth_audit ORDER BY id DESC LIMIT 100')]

# Operator can execute existing authorized monitoring and acknowledge incidents; only
# admin may change authorization, configuration, recipients or tenant-local clients.
OPERATOR_POST={'/api/availability/run','/api/browser/run','/api/availability/incidents/ack','/api/availability/notifications/test','/api/conversion/challenges','/api/conversion/receipt'}

def can_post(role,path):
    if path=='/api/auth/logout': return role in ROLES
    if role=='ADMIN': return True
    if role=='OPERATOR': return path in OPERATOR_POST or bool(re.fullmatch(r'/api/(?:journeys/[0-9]+/run|incidents/[0-9]+/ack)',path))
    return False
