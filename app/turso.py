"""Small DB-API facade over Turso libSQL's documented SQL-over-HTTP protocol.

No local replica, filesystem writes, native extensions, SQL interpolation, or
automatic write retries. An ambiguous network failure must not repeat a write.
"""
import base64
import binascii
import math
import hashlib
import threading
import sqlite3
from urllib.parse import urlsplit, urlunsplit
import httpx


def encode(value):
    if value is None:
        return {'type': 'null'}
    if isinstance(value, (bool, int)):
        return {'type': 'integer', 'value': str(int(value))}
    if isinstance(value, float) and math.isfinite(value):
        return {'type': 'float', 'value': value}
    if isinstance(value, str):
        return {'type': 'text', 'value': value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {'type': 'blob', 'base64': base64.b64encode(value).decode()}
    raise TypeError('Unsupported SQL parameter type.')


def decode(value):
    kind = value['type']
    if kind == 'null':
        return None
    if kind == 'integer':
        return int(value['value'])
    if kind == 'float':
        return float(value['value'])
    if kind == 'blob':
        encoded=value.get('base64')
        if not isinstance(encoded,str):raise sqlite3.DatabaseError('Unexpected Turso blob encoding.')
        try:
            # libSQL responses may omit RFC 4648 padding; Python 3.12 requires it.
            return base64.b64decode(encoded+'='*(-len(encoded)%4),validate=True)
        except (binascii.Error,ValueError):
            raise sqlite3.DatabaseError('Unexpected Turso blob encoding.') from None
    if kind == 'text':
        return value['value']
    raise sqlite3.DatabaseError('Unexpected Turso value type.')


class Cursor:
    def __init__(self, result):
        columns = [c['name'] for c in result.get('cols', [])]
        self.rows = [dict(zip(columns, map(decode, row))) for row in result.get('rows', [])]
        self.rowcount = result.get('affected_row_count', 0)

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows


_HTTP = threading.local()


def pooled_client(url,token):
    # Reuse TLS connections in each server thread; SQL transaction batons remain per Connection.
    key=(httpx.Client,url,hashlib.sha256(token.encode()).digest())
    previous=getattr(_HTTP,'entry',None)
    if previous and previous[0]==key and not previous[1].is_closed:return previous[1]
    if previous:previous[1].close()
    client=httpx.Client(headers={'Authorization':'Bearer '+token},timeout=15,follow_redirects=False,
                        limits=httpx.Limits(max_connections=8,max_keepalive_connections=4,keepalive_expiry=30))
    _HTTP.entry=(key,client)
    return client


class Connection:
    def __init__(self, url, token, *, transactional=True, transport=None):
        parsed = urlsplit(url)
        if parsed.scheme not in {'libsql', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}:
            raise RuntimeError('Use the libsql:// or https:// database URL, without a path or query.')
        self.url = urlunsplit(('https', parsed.netloc, '/v2/pipeline', '', ''))
        self.owns_client = transport is not None
        self.client = httpx.Client(headers={'Authorization': 'Bearer ' + token}, timeout=15, follow_redirects=False, transport=transport) if self.owns_client else pooled_client(self.url,token)
        self.baton = None
        self.transactional = transactional

    def _pipeline(self, requests, *, close=False):
        if close:
            requests = requests + [{'type': 'close'}]
        body = {'requests': requests}
        if self.baton:
            body['baton'] = self.baton
        try:
            response = self.client.post(self.url, json=body)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            raise sqlite3.OperationalError('Turso request failed; check connectivity, database URL and token.') from None
        self.baton = payload.get('baton')
        if payload.get('base_url'):
            # Routing URL is provided by the authenticated database service.
            base = urlsplit(payload['base_url'])
            if base.scheme != 'https' or base.username or base.password or base.query or base.fragment:
                raise sqlite3.OperationalError('Invalid Turso routing URL.')
            original = urlsplit(self.url).hostname
            if base.hostname != original and not (original.endswith('.turso.io') and (base.hostname or '').endswith('.turso.io')):
                raise sqlite3.OperationalError('Unexpected Turso routing host.')
            self.url = urlunsplit((base.scheme, base.netloc, '/v2/pipeline', '', ''))
        results = payload.get('results', [])
        if len(results) != len(requests):
            raise sqlite3.OperationalError('Incomplete Turso response.')
        for item in results:
            if item.get('type') == 'error':
                code = item.get('error', {}).get('code', '')
                error = sqlite3.IntegrityError if code.startswith('SQLITE_CONSTRAINT') else sqlite3.OperationalError
                # Provider error strings can contain SQL values; do not expose them.
                raise error('Database constraint rejected the change.' if error is sqlite3.IntegrityError else 'Turso could not execute the database operation.')
        return [item['response'].get('result', {}) for item in results if item['response']['type'] == 'execute']

    @staticmethod
    def statement(sql, args=()):
        return {'type': 'execute', 'stmt': {'sql': sql, 'args': [encode(v) for v in args], 'want_rows': True}}

    def execute(self, sql, args=()):
        requests = [self.statement(sql, args)]
        if not self.transactional:
            requests.insert(0, self.statement('PRAGMA foreign_keys=ON'))
        return Cursor(self._pipeline(requests, close=not self.transactional)[-1])

    def executemany(self, sql, rows):
        rows = list(rows)
        changed = 0
        for index in range(0, len(rows), 100):
            requests = [self.statement(sql, args) for args in rows[index:index + 100]]
            if not self.transactional:
                requests.insert(0, self.statement('PRAGMA foreign_keys=ON'))
            results = self._pipeline(requests, close=not self.transactional)
            changed += sum(r.get('affected_row_count', 0) for r in results)
        return Cursor({'affected_row_count': changed})

    def executescript(self, script):
        # Schema scripts contain only application-owned DDL, no triggers or literals containing semicolons.
        statements = [self.statement(s) for s in script.split(';') if s.strip()]
        if statements:
            if not self.transactional:
                statements.insert(0, self.statement('PRAGMA foreign_keys=ON'))
            self._pipeline(statements, close=not self.transactional)

    def __enter__(self):
        if self.transactional:
            try:
                self._pipeline([self.statement('PRAGMA foreign_keys=ON'), self.statement('BEGIN')])
            except BaseException:
                self.close()
                raise
        return self

    def __exit__(self, error_type, error, traceback):
        try:
            if self.transactional and self.baton:
                if error_type:
                    try:
                        self._pipeline([self.statement('ROLLBACK')], close=True)
                    except sqlite3.Error:
                        pass
                else:
                    self._pipeline([self.statement('COMMIT')], close=True)
        finally:
            self.close()

    def close(self):
        if self.baton:
            try:self._pipeline([],close=True)
            except sqlite3.Error:pass
            self.baton=None
        if self.owns_client:self.client.close()
