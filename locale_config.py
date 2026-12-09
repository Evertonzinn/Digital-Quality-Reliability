"""Tenant-local locale; no implicit currency conversion or translation of customer data."""
import json
from pathlib import Path

LOCALES=('pt-BR','en-US','de-DE')
DEFAULT='pt-BR'
CATALOG=json.loads((Path(__file__).resolve().parent/'locales.json').read_text(encoding='utf-8'))

def initialize(c):
    c.execute("CREATE TABLE IF NOT EXISTS organization_locale (id INTEGER PRIMARY KEY CHECK(id=1), locale TEXT NOT NULL CHECK(locale IN ('pt-BR','en-US','de-DE')))")
    c.execute("INSERT OR IGNORE INTO organization_locale VALUES (1,'pt-BR')")

def get(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='organization_locale'").fetchone(): return DEFAULT
    row=c.execute('SELECT locale FROM organization_locale WHERE id=1').fetchone()
    return row[0] if row else DEFAULT

def validate(locale):
    if not isinstance(locale,str) or locale not in LOCALES: raise ValueError('Idioma não suportado.')
    return locale

def save(av,locale):
    validate(locale)
    with av.connect(av.db) as c:
        c.execute('BEGIN IMMEDIATE'); initialize(c)
        c.execute('UPDATE organization_locale SET locale=? WHERE id=1',(locale,))

def tr(locale,key,**values):
    locale=validate(locale)
    text=CATALOG.get(key,{}).get(locale,key)
    return text.format(**values) if values else text


def localize_html(source,locale):
    import re
    from html import escape
    validate(locale)
    # Static application templates only. Never pass user-provided HTML or evidence.
    source=source.replace('lang="pt-BR"',f'lang="{locale}"',1)
    source=re.sub(r'>([^<>]+)<',lambda m:'>'+escape(tr(locale,m[1]))+'<' if m[1] in CATALOG else m[0],source)
    return source.replace('aria-label="Navegação principal"','aria-label="'+escape(tr(locale,'Navegação principal'),quote=True)+'"')
