"""Safe deployment diagnostics; all transports and credentials are synthetic."""
import sqlite3
import sys

import httpx
import pytest

from app import db
from app.turso import Connection, TursoRequestError, request_timeout


@pytest.mark.parametrize('status,expected', [(401,'Authentication rejected'),(403,'Access denied'),(404,'endpoint not found'),(429,'rate limit'),(503,'HTTP error')])
def test_status_diagnostics_redact_provider_body_and_never_retry(status, expected):
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(status,text='private-body secret-token private-sql')
    with pytest.raises(TursoRequestError) as error:
        with Connection('libsql://example.turso.io','secret-token',transactional=False,transport=httpx.MockTransport(handler)) as conn:
            conn.execute('INSERT INTO users VALUES(?)',('private-sql',))
    assert len(calls)==1
    assert expected in str(error.value)
    assert str(status) in str(error.value)
    for secret in ['private-body','secret-token','private-sql','example.turso.io']:
        assert secret not in str(error.value)


@pytest.mark.parametrize('kind,expected', [(httpx.ReadTimeout,'timed out'),(httpx.ConnectTimeout,'timed out'),(httpx.ConnectError,'connection failed'),(httpx.RemoteProtocolError,'transport failed')])
def test_network_errors_are_classified_without_exception_details(kind,expected):
    calls=[]
    def handler(request):
        calls.append(request)
        raise kind('secret-token private-sql',request=request)
    with pytest.raises(TursoRequestError) as error:
        with Connection('libsql://example.turso.io','secret-token',transactional=False,transport=httpx.MockTransport(handler)) as conn:
            conn.execute('SELECT 1')
    assert len(calls)==1
    assert expected in str(error.value)
    assert 'secret-token' not in str(error.value)
    assert 'private-sql' not in str(error.value)


@pytest.mark.parametrize('body', ['<html>private-body</html>','[]'])
def test_unexpected_response_is_redacted(body):
    with pytest.raises(TursoRequestError) as error:
        with Connection('libsql://example.turso.io','fake',transactional=False,transport=httpx.MockTransport(lambda request:httpx.Response(200,text=body))) as conn:
            conn.execute('SELECT 1')
    assert 'private-body' not in str(error.value)


def test_maintenance_timeout_does_not_extend_connect_timeout(monkeypatch):
    monkeypatch.delenv('JOBHUNT_TURSO_TIMEOUT',raising=False)
    assert request_timeout()==15
    monkeypatch.setenv('JOBHUNT_TURSO_TIMEOUT','120')
    with Connection('libsql://example.turso.io','fake',transactional=False,transport=httpx.MockTransport(lambda request:httpx.Response(200))) as conn:
        assert conn.client.timeout.read==120
        assert conn.client.timeout.connect==15
    for invalid in ['nan','inf','bad','0','301']:
        monkeypatch.setenv('JOBHUNT_TURSO_TIMEOUT',invalid)
        with pytest.raises(RuntimeError):request_timeout()


def test_check_schema_preserves_connection_failure(monkeypatch):
    def fail(*args,**kwargs):raise TursoRequestError('Turso HTTP 401: Authentication rejected.')
    monkeypatch.setattr(db,'query',fail)
    with pytest.raises(TursoRequestError,match='401'):db.check_schema()


def test_doctor_only_reads_probe_and_schema_metadata(monkeypatch,tmp_path,capsys):
    from tools import deploy_db
    import dotenv
    envfile=tmp_path/'fake.env'
    envfile.write_text('')
    monkeypatch.setattr(dotenv,'load_dotenv',lambda *args,**kwargs:None)
    monkeypatch.setenv('TURSO_DATABASE_URL','libsql://example.turso.io')
    monkeypatch.setenv('TURSO_AUTH_TOKEN','fake')
    monkeypatch.delenv('VERCEL',raising=False)
    queries=[]
    def query(sql):
        queries.append(sql)
        if 'sqlite_master' in sql:return [{'name':'app_meta'}]
        if 'schema_version' in sql:return [{'value':'3'}]
        return [{'connection_ok':1}]
    monkeypatch.setattr(db,'query',query)
    def unexpected(*args,**kwargs):raise AssertionError('Doctor must not write')
    monkeypatch.setattr(db,'init',unexpected)
    monkeypatch.setattr(db,'execute',unexpected)
    monkeypatch.setattr(sys,'argv',['deploy_db.py','doctor','--env-file',str(envfile),'--timeout','30'])
    # Restore the CLI overrides after this test.
    for key in ['JOBHUNT_DB_BACKEND','SEARCH_BACKEND','JOBHUNT_TURSO_TIMEOUT']:
        monkeypatch.setenv(key,'sqlite' if key=='JOBHUNT_DB_BACKEND' else 'local' if key=='SEARCH_BACKEND' else '15')
    deploy_db.main()
    assert len(queries)==3
    output=capsys.readouterr().out
    assert 'Schema marker: 3' in output
    assert 'Read-only check passed' in output
    assert 'example.turso.io' not in output
