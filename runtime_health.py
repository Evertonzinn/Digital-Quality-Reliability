"""Bounded local readiness; never probe external services or expose tenant data."""
import sqlite3


def ready(server):
    contexts = tuple(server.organizations.values()) if hasattr(server, 'organizations') else (server,)
    registry=getattr(server,'organizations',None)
    if registry is not None and hasattr(registry,'ready') and not registry.ready(): return False
    if not contexts:
        return False
    try:
        for context in contexts:
            with context.auth.connect(context.auth.db) as conn:
                if not conn.execute("SELECT 1 FROM auth_users WHERE active=1 AND role='ADMIN' LIMIT 1").fetchone():
                    return False
                conn.execute('SELECT id FROM availability_runs LIMIT 1').fetchone()
        return all(worker.thread.is_alive() for worker in getattr(server, 'background_workers', ()))
    except (AttributeError, OSError, sqlite3.Error):
        return False
