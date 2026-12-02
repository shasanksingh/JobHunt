"""Explicit local/cloud modes; never fall back to ephemeral SQLite on Vercel."""
import os
from urllib.parse import urlsplit


def database_backend():
    return os.getenv('JOBHUNT_DB_BACKEND', 'sqlite').strip().lower()


def queued():
    return os.getenv('SEARCH_BACKEND', 'local').strip().lower() == 'vercel'


def validate():
    backend = database_backend()
    if backend not in {'sqlite', 'turso'}:
        raise RuntimeError('JOBHUNT_DB_BACKEND must be sqlite or turso.')
    if os.getenv('SEARCH_BACKEND', 'local') not in {'local', 'vercel'}:
        raise RuntimeError('SEARCH_BACKEND must be local or vercel.')
    if backend == 'turso' and not all(os.getenv(k) for k in ['TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN']):
        raise RuntimeError('Set both server-side Turso database credentials.')
    if os.getenv('VERCEL') == '1':
        if backend != 'turso' or not queued():
            raise RuntimeError('Vercel requires JOBHUNT_DB_BACKEND=turso and SEARCH_BACKEND=vercel.')
        origin = urlsplit(os.getenv('APP_ORIGIN') or ('https://' + os.environ['VERCEL_URL'] if os.getenv('VERCEL_URL') else ''))
        if origin.scheme != 'https' or not origin.hostname or origin.path not in {'', '/'}:
            raise RuntimeError('Set APP_ORIGIN to the exact deployed HTTPS origin.')
        if os.getenv('COOKIE_SECURE', '').lower() != 'true':
            raise RuntimeError('Set COOKIE_SECURE=true on Vercel.')
