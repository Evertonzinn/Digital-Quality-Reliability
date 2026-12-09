"""Master-only identity, separate vault, mandatory TOTP, revocable sessions."""
import hmac
import secrets
import time
import threading
import os
from pathlib import Path
from auth import USERNAME, TOKEN, valid_password, password_hash, matching_step, digest
from credential_vault import seal, unseal
from tenancy import checked, private_dir
from server import connect

IDLE=900
ABSOLUTE=14400
WINDOW=300
MAX_ATTEMPTS=8

class Identity:
    def __init__(self, root):
        self.root=private_dir(Path(root).absolute())
        self.db=self.root/'master.sqlite3'
        if self.db.exists() or self.db.is_symlink(): checked(self.db)
        else:
            fd=os.open(self.db,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
        os.chmod(self.db,0o600)
        self.lock=threading.Lock()
        with connect(self.db) as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS master_users(username TEXT PRIMARY KEY,salt BLOB NOT NULL,verifier BLOB NOT NULL,totp BLOB NOT NULL,last_step INTEGER NOT NULL DEFAULT -1);
            CREATE TABLE IF NOT EXISTS master_sessions(digest TEXT PRIMARY KEY,username TEXT NOT NULL REFERENCES master_users(username),csrf TEXT NOT NULL,created INTEGER NOT NULL,seen INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS master_attempts(slot INTEGER PRIMARY KEY,n INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS master_audit(id INTEGER PRIMARY KEY,created INTEGER NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,target TEXT NOT NULL,result TEXT NOT NULL);''')

    def create(self, username, password, secret, enrolled_step):
        if not isinstance(username,str) or not USERNAME.fullmatch(username) or not valid_password(password): raise ValueError('Usuário inválido ou senha fora de 12–128 caracteres.')
        if type(enrolled_step) is not int or enrolled_step<0: raise ValueError('Confirme o MFA.')
        salt=secrets.token_bytes(16)
        with connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM master_users').fetchone(): raise ValueError('Master já provisionado. Não há criação pública de contas.')
            cipher=seal(self.db,'master:'+username,'totp',1,{'secret':secret},create=True)
            c.execute('INSERT INTO master_users VALUES (?,?,?,?,?)',(username,salt,password_hash(password,salt),cipher,enrolled_step))
            self._audit(c,username,'PROVISION','master','OK')

    def _audit(self,c,actor,action,target,result):
        c.execute('INSERT INTO master_audit(created,actor,action,target,result) VALUES (?,?,?,?,?)',(int(time.time()),actor,action,target,result))

    def audit(self,actor,action,target,result):
        with connect(self.db) as c: self._audit(c,actor,action,target,result)

    def recent(self):
        with connect(self.db) as c: return [dict(r) for r in c.execute('SELECT * FROM master_audit ORDER BY id DESC LIMIT 50')]

    def _attempt(self,c,now):
        slot=now//WINDOW
        c.execute('DELETE FROM master_attempts WHERE slot<?',(slot,))
        row=c.execute('SELECT n FROM master_attempts WHERE slot=?',(slot,)).fetchone()
        if row and row[0]>=MAX_ATTEMPTS: return False
        c.execute('INSERT INTO master_attempts VALUES (?,1) ON CONFLICT(slot) DO UPDATE SET n=n+1',(slot,));return True

    def _step(self,row,code,now):
        if not row: return None
        data=unseal(self.db,{'host':'master:'+row['username'],'channel':'totp','revision':1,'ciphertext':row['totp']})
        return matching_step(data['secret'],code,now,row['last_step']) if data else None

    def login(self,username,password,code,now=None):
        now=int(time.time()) if now is None else now
        if not self.lock.acquire(False):return 429,None
        try:
            with connect(self.db) as c:
                c.execute('BEGIN IMMEDIATE')
                if not self._attempt(c,now):return 429,None
                row=c.execute('SELECT * FROM master_users WHERE username=?',(username,)).fetchone() if isinstance(username,str) and USERNAME.fullmatch(username) else None
                valid=valid_password(password)
                candidate=password_hash(password if valid else 'invalid-password',row['salt'] if row else b'\0'*16)
                step=self._step(row,code,now) if row and valid and hmac.compare_digest(candidate,row['verifier']) else None
                if step is None:
                    self._audit(c,'ANONYMOUS','LOGIN','master','DENIED');return 401,None
                c.execute('UPDATE master_users SET last_step=? WHERE username=?',(step,username))
                c.execute('DELETE FROM master_sessions') # single active master session
                token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
                c.execute('INSERT INTO master_sessions VALUES (?,?,?,?,?)',(digest(token),username,csrf,now,now))
                self._audit(c,username,'LOGIN','master','OK');return 200,token
        finally:self.lock.release()

    def session(self,token,now=None):
        if not isinstance(token,str) or not TOKEN.fullmatch(token):return None
        now=int(time.time()) if now is None else now
        with connect(self.db) as c:
            row=c.execute('SELECT * FROM master_sessions WHERE digest=?',(digest(token),)).fetchone()
            if not row or not 0<=now-row['created']<ABSOLUTE or not 0<=now-row['seen']<IDLE:return None
            if now-row['seen']>=60:c.execute('UPDATE master_sessions SET seen=? WHERE digest=?',(now,row['digest']))
            return {'username':row['username'],'csrf':row['csrf'],'role':'MASTER'}

    def step_up(self,session,code,now=None):
        now=int(time.time()) if now is None else now
        with connect(self.db) as c:
            c.execute('BEGIN IMMEDIATE')
            if not self._attempt(c,now):return False
            row=c.execute('SELECT * FROM master_users WHERE username=?',(session['username'],)).fetchone()
            active=c.execute('SELECT 1 FROM master_sessions WHERE username=? AND csrf=? AND created>? AND seen>?',(session['username'],session['csrf'],now-ABSOLUTE,now-IDLE)).fetchone()
            step=self._step(row,code,now) if active else None
            if step is None:return False
            c.execute('UPDATE master_users SET last_step=? WHERE username=?',(step,session['username']));return True

    def logout(self,token):
        if isinstance(token,str) and TOKEN.fullmatch(token):
            with connect(self.db) as c:c.execute('DELETE FROM master_sessions WHERE digest=?',(digest(token),))
