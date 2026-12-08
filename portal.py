"""Read-only customer boundary and organization-local textual branding."""
import re
import time
from datetime import datetime, timedelta, timezone
from history import summarize

DEFAULT_BRAND = {'name':'Digital Quality & Reliability','color':'#17365D'}


def valid_brand(name, color):
    if not isinstance(name,str) or not 1<=len(name.strip())<=60 or not name.strip().isprintable():
        raise ValueError('Nome comercial: 1 a 60 caracteres imprimíveis.')
    if not isinstance(color,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',color):
        raise ValueError('Cor deve usar o formato #RRGGBB.')
    rgb=[int(color[i:i+2],16)/255 for i in (1,3,5)]
    luminance=sum(w*(v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4) for w,v in zip((.2126,.7152,.0722),rgb))
    if 1.05/(luminance+.05)<4.5:
        raise ValueError('Escolha uma cor mais escura, com contraste mínimo de 4,5:1 sobre branco.')
    return {'name':name.strip(),'color':color.upper()}


def brand(c):
    row=c.execute('SELECT name,color FROM portal_brand WHERE singleton=1').fetchone()
    return valid_brand(row['name'],row['color']) if row else dict(DEFAULT_BRAND)


def save_brand(av,name,color):
    b=valid_brand(name,color)
    with av.connect(av.db) as c:
        c.execute('INSERT INTO portal_brand VALUES (1,?,?) ON CONFLICT(singleton) DO UPDATE SET name=excluded.name,color=excluded.color',(b['name'],b['color']))


def customer(c,username):
    row=c.execute('''SELECT p.id,p.name FROM portal_accounts a JOIN auth_users u ON u.username=a.username
        JOIN portfolio_clients p ON p.id=a.client_id WHERE a.username=? AND u.active=1 AND p.archived=0''',(username,)).fetchone()
    if not row: raise PermissionError('Cliente não autorizado ou inativo.')
    return dict(row)


def scopes(c,username,host=None):
    client=customer(c,username)
    args=[client['id']]
    sql='''SELECT m.host,m.name,m.state,b.since,b.after_run,b.after_browser
        FROM portfolio_assignments a JOIN portal_boundaries b ON b.host=a.host
        JOIN availability_monitors m ON m.host=a.host WHERE a.client_id=? AND m.state<>'ARCHIVED' '''
    if host is not None: sql+='AND m.host=?';args.append(host)
    return client,[dict(r) for r in c.execute(sql+' ORDER BY m.name,m.host',args)]


def dashboard(av,username,now=None):
    end=(now or datetime.now(timezone.utc)).replace(microsecond=0); start=end-timedelta(hours=24)
    with av.connect(av.db) as c:
        c.execute('BEGIN')
        client,monitors=scopes(c,username)
        for m in monitors:
            rows=[dict(r) for r in c.execute('''SELECT id,created_at,status,duration_ms FROM availability_runs
                WHERE host=? AND id>? AND created_at>? AND created_at>=? AND created_at<=? ORDER BY id''',
                (m['host'],m['after_run'],m['since'],start.isoformat(),end.isoformat()))]
            m['summary']=summarize(rows);m['latest']=rows[-1] if rows else None
            m['incidents']=[dict(r) for r in c.execute('''SELECT i.id,i.kind,i.severity,i.state,a.created_at AS confirmed_at,z.created_at AS resolved_at
                FROM https_incidents i JOIN availability_runs f ON f.id=i.first_run JOIN availability_runs a ON a.id=i.confirmed_run
                LEFT JOIN availability_runs z ON z.id=i.resolved_run WHERE i.host=? AND f.id>? AND f.created_at>? AND a.created_at<=?
                AND (z.created_at IS NULL OR z.created_at>=?) ORDER BY a.created_at DESC LIMIT 20''',
                (m['host'],m['after_run'],m['since'],end.isoformat(),start.isoformat()))]
            for i in m['incidents']:
                if i['resolved_at'] and i['resolved_at']>end.isoformat(): i['resolved_at']=None
            del m['after_run'],m['after_browser']
        return {'client':client['name'],'brand':brand(c),'monitors':monitors,'start':start.isoformat(),'end':end.isoformat()}


def administration(av):
    with av.connect(av.db) as c:
        c.execute('BEGIN')
        return {'brand':brand(c),'clients':[dict(r) for r in c.execute('SELECT id,name FROM portfolio_clients WHERE archived=0 ORDER BY name')],
                'accounts':[dict(r) for r in c.execute('''SELECT u.username,u.active,p.name AS client,p.archived FROM portal_accounts a
                JOIN auth_users u ON u.username=a.username JOIN portfolio_clients p ON p.id=a.client_id ORDER BY u.username''')]}


def revoke(av,username,actor):
    if not isinstance(username,str): raise ValueError('Conta inválida.')
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute('SELECT 1 FROM portal_accounts WHERE username=?',(username,)).fetchone(): raise KeyError('Conta não encontrada.')
        c.execute('UPDATE auth_users SET active=0 WHERE username=?',(username,))
        c.execute('DELETE FROM auth_sessions WHERE username=?',(username,))
        c.execute('INSERT INTO auth_audit(created,actor,action,result) VALUES (?,?,?,?)',(int(time.time()),actor,'REVOKE_PORTAL_ACCOUNT',200))
