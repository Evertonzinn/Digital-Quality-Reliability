"""Local AES-256-GCM vault. Key file is separate from SQLite, never in API responses."""
import json
import os
import stat
from pathlib import Path


def _cipher():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM
    except ImportError:
        raise ValueError('Instale python3-cryptography para configurar integrações.') from None


def key_path(db):
    return Path(str(db) + '.key')


def read_key(db, create=False):
    path = key_path(db)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if not create:
            raise ValueError('Chave local ausente. Restaure a chave original.') from None
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(os.urandom(32)); f.flush(); os.fsync(f.fileno())
        except FileExistsError:
            pass
        fd = os.open(path, flags)
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) != 0o600:
            raise ValueError('Chave local deve pertencer ao operador e ter permissão 0600.')
        key = f.read(33)
    if len(key) != 32:
        raise ValueError('Chave local inválida. Restaure a chave original.')
    return key


def aad(host, channel, revision):
    return json.dumps(['dqr-integrations-v1', host, channel, revision], separators=(',', ':')).encode()


def seal(db, host, channel, revision, conf, create=False):
    cls = _cipher()
    nonce = os.urandom(12)
    return nonce + cls(read_key(db, create)).encrypt(nonce, json.dumps(conf).encode(), aad(host, channel, revision))


def unseal(db, row):
    try:
        data = row['ciphertext']; cls = _cipher()
        result = json.loads(cls(read_key(db)).decrypt(data[:12], data[12:], aad(row['host'], row['channel'], row['revision'])))
        if not isinstance(result, dict):
            raise ValueError()
        result['_revision'] = row['revision']
        return result
    except Exception:
        # No legacy fallback on a configured but unreadable integration.
        return None
