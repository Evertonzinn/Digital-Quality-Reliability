"""Local organization catalog. DB-per-tenant, trusted local operator only."""
import fcntl
import os
import re
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path

SLUG = re.compile(r'[a-z][a-z0-9-]{2,31}')
MAX_ORGS = 3
DEFAULT = 'local'


def slug(value):
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError('Organização: 3 a 32 caracteres, letras minúsculas, números e hífen.')
    return value


def checked(path, directory=False):
    s = path.lstat()
    kind = stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)
    if not kind or s.st_uid != os.getuid() or (not directory and s.st_nlink != 1):
        raise ValueError('Arquivo ou diretório de organização inseguro.')
    return path


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    checked(path, True)
    os.chmod(path, 0o700)
    return path


@contextmanager
def _lock(path, shared=False):
    fd = os.open(str(path)+'.lock', os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1:
            raise ValueError('Lock inválido.')
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX)|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def exclusive(path):
    return _lock(path)


def shared(path):
    return _lock(path, shared=True)


class Catalog:
    def __init__(self, root, connect):
        self.root = private_dir(Path(root).absolute())
        self.connect = connect
        self.path = self.root/'organizations.sqlite3'
        if self.path.exists() or self.path.is_symlink(): checked(self.path)
        with connect(self.path) as c:
            c.execute('CREATE TABLE IF NOT EXISTS organizations(slug TEXT PRIMARY KEY, name TEXT NOT NULL)')
            c.execute('INSERT OR IGNORE INTO organizations VALUES (?,?)',(DEFAULT,'Workspace local'))
        os.chmod(self.path,0o600)

    def database(self, key):
        key = slug(key)
        path = self.root/'dqr.sqlite3' if key == DEFAULT else private_dir(private_dir(self.root/'organizations')/key)/'dqr.sqlite3'
        if path.exists() or path.is_symlink(): checked(path)
        vault = Path(str(path)+'.key')
        if vault.exists() or vault.is_symlink(): checked(vault)
        return path

    def list(self):
        with self.connect(self.path) as c:
            rows = [dict(r) for r in c.execute('SELECT slug,name FROM organizations ORDER BY slug')]
        if len(rows)>MAX_ORGS: raise ValueError('Limite local de organizações excedido.')
        return rows

    def get(self, key):
        key=slug(key)
        for row in self.list():
            if row['slug']==key: return row
        raise ValueError('Organização não cadastrada.')

    def create(self, key, name, provision, *, online=False):
        key=slug(key)
        if not isinstance(name,str) or not 1<=len(name.strip())<=80 or not name.strip().isprintable():
            raise ValueError('Nome inválido.')
        with (shared if online else exclusive)(self.path), self.connect(self.path) as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM organizations WHERE slug=?',(key,)).fetchone(): raise ValueError('Organização existente.')
            if c.execute('SELECT count(*) FROM organizations').fetchone()[0]>=MAX_ORGS: raise ValueError('Limite local de 3 organizações.')
            db=self.database(key)
            if db.exists() or Path(str(db)+'.key').exists(): raise ValueError('Banco ou chave preexistente; não será adotado automaticamente.')
            # No registration until provisioning has succeeded. On failure retain files for manual review.
            with exclusive(db):
                provision(db)
                checked(db); os.chmod(db,0o600)
            c.execute('INSERT INTO organizations VALUES (?,?)',(key,name.strip()))
