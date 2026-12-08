"""Customer portfolio and assignment watermarks; portal authorization lives in portal.py."""
import time
from availability import hostname, monitor_name


def initialize(c):
    c.execute('''CREATE TABLE IF NOT EXISTS portfolio_clients (
        id INTEGER PRIMARY KEY,name TEXT NOT NULL COLLATE NOCASE UNIQUE,created_at INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)))''')
    c.execute('''CREATE TABLE IF NOT EXISTS portfolio_assignments (
        host TEXT PRIMARY KEY REFERENCES availability_monitors(host),
        client_id INTEGER NOT NULL REFERENCES portfolio_clients(id))''')
    # Keep a cutover watermark for every assignment. Existing assignments start
    # at migration time; old observations are never implicitly shared.
    c.execute("""CREATE TABLE IF NOT EXISTS portal_boundaries (
        host TEXT PRIMARY KEY REFERENCES portfolio_assignments(host) ON DELETE CASCADE,
        since TEXT NOT NULL, after_run INTEGER NOT NULL, after_browser INTEGER NOT NULL)""")
    values="""SELECT host,strftime('%Y-%m-%dT%H:%M:%S+00:00','now'),
        coalesce((SELECT max(id) FROM availability_runs WHERE host=a.host),0),
        coalesce((SELECT max(id) FROM browser_runs WHERE host=a.host),0)
        FROM portfolio_assignments a"""
    c.execute('INSERT OR IGNORE INTO portal_boundaries '+values)
    for operation,condition in [('INSERT',''),('UPDATE OF client_id',' WHEN OLD.client_id<>NEW.client_id')]:
        trigger='portal_boundary_'+operation.split()[0].lower()
        c.execute(f"""CREATE TRIGGER IF NOT EXISTS {trigger} AFTER {operation} ON portfolio_assignments{condition}
            BEGIN INSERT INTO portal_boundaries {values} WHERE a.host=NEW.host
            ON CONFLICT(host) DO UPDATE SET since=excluded.since,after_run=excluded.after_run,after_browser=excluded.after_browser; END""")
    c.execute("""CREATE TABLE IF NOT EXISTS portal_brand (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), name TEXT NOT NULL, color TEXT NOT NULL)""")


def create(av,name):
    name=monitor_name(name)
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT count(*) FROM portfolio_clients').fetchone()[0]>=100: raise ValueError('Limite de clientes locais atingido.')
        if c.execute('SELECT 1 FROM portfolio_clients WHERE name=?',(name,)).fetchone(): raise ValueError('Cliente já cadastrado.')
        return c.execute('INSERT INTO portfolio_clients(name,created_at) VALUES (?,?)',(name,int(time.time()))).lastrowid


def assign(av,host,client_id):
    host=hostname(host)
    if client_id is not None and (type(client_id) is not int or client_id<1): raise ValueError('Cliente inválido.')
    # Do not transfer a monitor during an in-flight HTTPS probe.
    if not av.lock.acquire(blocking=False): raise ValueError('Aguarde o término da verificação HTTPS.')
    try:
        with av.connect(av.db) as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM availability_monitors WHERE host=?',(host,)).fetchone(): raise KeyError('Monitor não encontrado.')
            if client_id is None: c.execute('DELETE FROM portfolio_assignments WHERE host=?',(host,)); return
            if not c.execute('SELECT 1 FROM portfolio_clients WHERE id=? AND archived=0',(client_id,)).fetchone(): raise ValueError('Cliente inexistente ou arquivado.')
            c.execute('INSERT INTO portfolio_assignments VALUES (?,?) ON CONFLICT(host) DO UPDATE SET client_id=excluded.client_id',(host,client_id))
    finally: av.lock.release()

def archive(av,cid):
    if type(cid) is not int or cid<1: raise ValueError('Cliente inválido.')
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM portfolio_assignments WHERE client_id=?',(cid,)).fetchone(): raise ValueError('Desvincule ou reatribua os monitores antes de arquivar.')
        if not c.execute('UPDATE portfolio_clients SET archived=1 WHERE id=? AND archived=0',(cid,)).rowcount: raise KeyError('Cliente não encontrado.')


def snapshot(c):
    clients=[dict(r) for r in c.execute('SELECT * FROM portfolio_clients ORDER BY archived,name')]
    assignments={r['host']:r['client_id'] for r in c.execute('SELECT * FROM portfolio_assignments')}
    return {'clients':clients,'assignments':assignments}
