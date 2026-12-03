import asyncio
import importlib.util
import json
from pathlib import Path
import secrets
import sqlite3
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, runtime, search_queue, service
from app.main import app, ORIGIN
from app.models import Filters
from app.turso import Connection, encode, decode

HEADERS = {'Origin': ORIGIN}


class LibsqlServer:
    """Exercise real SQL, transactions and constraints through the HTTP wire format."""
    def __init__(self, path):
        self.path = path
        self.connections = {}
        self.calls = 0
        self.statements = []

    def handle(self, request):
        self.calls += 1
        assert request.url.scheme == 'https'
        assert request.url.path == '/v2/pipeline'
        assert request.headers['authorization'] == 'Bearer test-only-token'
        body = json.loads(request.content)
        baton = body.get('baton') or secrets.token_hex(12)
        connection = self.connections.get(baton)
        if connection is None:
            connection = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            self.connections[baton] = connection
        results = []
        for operation in body['requests']:
            if operation['type'] == 'close':
                connection.close()
                del self.connections[baton]
                baton = None
                results.append({'type':'ok','response':{'type':'close'}})
                continue
            statement = operation['stmt']
            sql = statement['sql']
            self.statements.append(sql)
            try:
                cursor = connection.execute(sql, [decode(v) for v in statement.get('args', [])])
                rows = cursor.fetchall()
                result = {'cols':[{'name':c[0]} for c in cursor.description or []], 'rows':[[encode(v) for v in r] for r in rows], 'affected_row_count':max(cursor.rowcount,0)}
                results.append({'type':'ok','response':{'type':'execute','result':result}})
            except sqlite3.Error as error:
                results.append({'type':'error','error':{'code':'SQLITE_CONSTRAINT_UNIQUE' if isinstance(error,sqlite3.IntegrityError) else 'SQLITE_ERROR','message':'private provider error'}})
        return httpx.Response(200, json={'baton':baton,'base_url':None,'results':results})

    def close(self):
        for connection in self.connections.values():
            connection.close()


@pytest.fixture
def remote(tmp_path, monkeypatch):
    import app.turso as turso
    monkeypatch.delenv('VERCEL', raising=False)
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','turso')
    monkeypatch.setenv('TURSO_DATABASE_URL','libsql://test.turso.io')
    monkeypatch.setenv('TURSO_AUTH_TOKEN','test-only-token')
    monkeypatch.setenv('SEARCH_BACKEND','vercel')
    server = LibsqlServer(tmp_path/'remote.sqlite')
    monkeypatch.setattr(turso,'Connection',lambda url,token,**kw:Connection(url,token,transport=httpx.MockTransport(server.handle),**kw))
    db.init(interrupt_runs=False)
    yield server
    server.close()


@pytest.fixture
def ready(remote):
    user_id, agent_id = db.uid(), db.uid()
    db.execute('INSERT INTO users VALUES(?,?,?,?,?)',(user_id,'owner@example.test','Owner',db.password_hash('Test-only password 123!'),time.time()))
    filters = Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=1).model_dump(mode='json')
    profile = {'skills':['Python','RAG'],'experience_years':2.1}
    db.execute('INSERT INTO agents(id,user_id,name,stage,profile,filters,resume_text,created) VALUES(?,?,?,?,?,?,?,?)',(agent_id,user_id,'Private agent','ready',db.encode(profile),db.encode(filters),'PRIVATE RESUME MUST NEVER ENTER THE QUEUE',time.time()))
    token = secrets.token_urlsafe(32)
    db.execute('INSERT INTO sessions VALUES(?,?,?)',(db.digest(token),user_id,time.time()+3600))
    return user_id, agent_id, token


def new_run(agent_id, *, old=False):
    run_id = db.uid()
    with db.connection() as c:
        c.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'running',?)",(run_id,agent_id,time.time()))
        c.execute('INSERT INTO queue_outbox VALUES(?,?,NULL,?)',(run_id,time.time()-60 if old else time.time(),db.encode({'filters':{'roles':['Original role']}})))
    return run_id


def test_remote_datatypes_constraints_and_transaction_rollback(remote):
    blob = b'\x00compressed-cache\xff'
    db.execute('INSERT INTO source_snapshots VALUES(?,?,?,?,?,?,?)',('key','ashby:openai',1.5,3,blob,'',0))
    assert db.query('SELECT payload,fetched FROM source_snapshots')[0] == {'payload':blob,'fetched':1.5}
    assert db.query('SELECT ? AS value',(2**60,))[0]['value'] == 2**60
    with pytest.raises(sqlite3.IntegrityError):
        with db.connection() as c:
            c.executemany('INSERT INTO app_meta VALUES(?,?)',[('rollback-me','a'),('rollback-me','b')])
    assert not db.query("SELECT * FROM app_meta WHERE key='rollback-me'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute('INSERT INTO sessions VALUES(?,?,?)',('unknown','missing-user',time.time()+10))
    assert db.throttle('test',1,60)
    assert not db.throttle('test',1,60)


def test_http_errors_are_redacted_and_writes_are_not_retried():
    calls = []
    def reject(request):
        calls.append(request)
        return httpx.Response(401,text='secret token and private SQL values')
    with pytest.raises(sqlite3.OperationalError) as error:
        with Connection('libsql://test.turso.io','secret-token',transactional=False,transport=httpx.MockTransport(reject)) as c:
            c.execute('INSERT INTO users VALUES(?)',('private-resume',))
    assert len(calls)==1
    assert 'secret-token' not in str(error.value) and 'private-resume' not in str(error.value)
    with pytest.raises(RuntimeError):
        Connection('https://user:password@test.turso.io','x')


def test_vercel_refuses_local_storage_or_unsecured_cookies(monkeypatch):
    monkeypatch.setenv('VERCEL','1')
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','sqlite')
    with pytest.raises(RuntimeError,match='Vercel requires'):runtime.validate()
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','turso')
    monkeypatch.setenv('SEARCH_BACKEND','vercel')
    monkeypatch.setenv('TURSO_DATABASE_URL','libsql://example.turso.io')
    monkeypatch.setenv('TURSO_AUTH_TOKEN','test-only-token')
    monkeypatch.setenv('APP_ORIGIN','https://jobhunt.example.com')
    monkeypatch.setenv('COOKIE_SECURE','false')
    with pytest.raises(RuntimeError,match='COOKIE_SECURE'):runtime.validate()
    monkeypatch.setenv('COOKIE_SECURE','true')
    runtime.validate()


def test_cold_starts_preserve_queued_runs_and_data(ready):
    user_id, agent_id, token = ready
    run_id = new_run(agent_id)
    for _ in range(2):
        with TestClient(app,base_url=ORIGIN) as client:
            client.cookies.set('jobhunt_session',token)
            assert client.get('/api/health').status_code==200
            assert client.get('/api/agent').json()['agent']['id']==agent_id
            assert 'PRIVATE RESUME' not in client.get('/api/agent').text
    assert db.query('SELECT status FROM runs WHERE id=?',(run_id,))[0]['status']=='running'
    assert db.query('SELECT id FROM users')[0]['id']==user_id


def test_handoff_uses_only_run_id_and_cancel_is_cross_worker(ready,monkeypatch):
    import vercel.queue
    from app.queue_worker import run_search
    _, agent_id, token = ready
    sent = []
    async def send(topic,payload,**options):
        sent.append((payload.model_dump(),options))
    monkeypatch.setattr(vercel.queue,'send',send)
    monkeypatch.setattr(service,'launch',lambda *args:pytest.fail('Cloud cannot launch an in-process task'))
    with TestClient(app,base_url=ORIGIN) as client:
        client.cookies.set('jobhunt_session',token)
        response = client.post('/api/search',json={},headers=HEADERS)
        assert response.status_code==200,response.text
        run_id = response.json()['run_id']
        assert sent[0][0]=={'run_id':run_id}
        assert sent[0][1]['idempotency_key']=='jobhunt-'+run_id
        assert db.query('SELECT delivered FROM queue_outbox')[0]['delivered']
        assert client.post('/api/search',json={},headers=HEADERS).status_code==409
        assert client.post('/api/search/cancel',json={},headers=HEADERS).status_code==200
    async def forbidden(*args,**kwargs):pytest.fail('Cancelled delivery must not execute')
    monkeypatch.setattr(service,'search',forbidden)
    from app.queue_worker import SearchRequest
    asyncio.run(run_search(SearchRequest(run_id=run_id)))
    assert db.query('SELECT status FROM runs WHERE id=?',(run_id,))[0]['status']=='cancelled'


def test_duplicate_delivery_claim_and_completed_replay(ready,monkeypatch):
    from vercel.queue import RetryAfter
    _, agent_id, _ = ready
    run_id = new_run(agent_id)
    calls = []
    async def scenario():
        started, release = asyncio.Event(),asyncio.Event()
        async def search(agent,run,lease_owner=None):
            calls.append(agent['filters'])
            assert search_queue.active(run,lease_owner)
            started.set()
            await release.wait()
            db.execute("UPDATE runs SET status='complete' WHERE id=?",(run,))
        monkeypatch.setattr(service,'search',search)
        first = asyncio.create_task(search_queue.process(run_id))
        await started.wait()
        with pytest.raises(RetryAfter):await search_queue.process(run_id)
        release.set()
        await first
        await search_queue.process(run_id)
    asyncio.run(scenario())
    assert calls==[{'roles':['Original role']}]


def test_stale_worker_cannot_write_after_lease_changes(ready):
    _, agent_id, _ = ready
    run_id = new_run(agent_id)
    db.execute('INSERT INTO search_leases VALUES(?,?,?,1)',(run_id,'new-owner',time.time()+240))
    agent = db.agent(ready[0])
    asyncio.run(service.search(agent,run_id,lease_owner='old-owner'))
    assert not db.query('SELECT * FROM matches')
    assert db.query('SELECT summary FROM runs WHERE id=?',(run_id,))[0]['summary']=='{}'


def test_failed_publish_does_not_leave_user_stuck(ready,monkeypatch):
    import vercel.queue
    async def fail(*args,**kwargs):raise RuntimeError('PRIVATE PROVIDER TOKEN')
    monkeypatch.setattr(vercel.queue,'send',fail)
    with TestClient(app,base_url=ORIGIN) as client:
        client.cookies.set('jobhunt_session',ready[2])
        response = client.post('/api/search',json={},headers=HEADERS)
        assert response.status_code==503
        assert 'PRIVATE PROVIDER TOKEN' not in response.text
        assert not db.query("SELECT id FROM runs WHERE status='running'")
        assert client.post('/api/search',json={},headers=HEADERS).status_code==503


def test_outbox_recovery_and_protected_maintenance(ready,monkeypatch):
    import vercel.queue
    run_id = new_run(ready[1],old=True)
    sent=[]
    async def send(topic,payload,**kw):sent.append(payload.run_id)
    monkeypatch.setattr(vercel.queue,'send',send)
    from app import inventory
    async def enqueue_inventory():return 7
    monkeypatch.setattr(inventory,'enqueue_daily',enqueue_inventory)
    monkeypatch.setenv('CRON_SECRET','test-only-maintenance-key-32-characters')
    with TestClient(app,base_url=ORIGIN) as client:
        assert client.get('/api/internal/maintenance').status_code==401
        client.cookies.set('jobhunt_session',ready[2])
        assert client.post('/api/admin/queue/recover',json={},headers=HEADERS).status_code==403
        response = client.get('/api/internal/maintenance',headers={'Authorization':'Bearer test-only-maintenance-key-32-characters'})
        assert response.status_code==200 and response.json()['recovered']==1
    assert sent==[run_id]
    assert asyncio.run(search_queue.recover_pending())==0


def test_migration_backup_preserves_passwords_and_clears_sessions(tmp_path,monkeypatch,remote):
    import tools.deploy_db as tool
    original = tmp_path/'source.sqlite'
    with sqlite3.connect(original) as c:
        c.executescript('CREATE TABLE runs(status TEXT);CREATE TABLE sessions(token TEXT);CREATE TABLE limits(key TEXT);CREATE TABLE users(password TEXT);')
        c.execute('INSERT INTO users VALUES(?)',('salt:existing-hash',))
        c.execute('INSERT INTO sessions VALUES(?)',('private-session',))
    monkeypatch.setattr(tool,'ROOT',tmp_path)
    monkeypatch.setattr(sys,'argv',['deploy_db.py','backup','--source',str(original)])
    tool.main()
    exported=next((tmp_path/'.local/exports').glob('*.sqlite'))
    with sqlite3.connect(exported) as c:
        assert c.execute('SELECT password FROM users').fetchone()[0]=='salt:existing-hash'
        assert c.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
    with sqlite3.connect(original) as c:
        assert c.execute('SELECT count(*) FROM sessions').fetchone()[0]==1


def test_v2_schema_without_source_health_is_rejected_and_migrates_preserving_data(tmp_path, monkeypatch):
    legacy = tmp_path / 'v2.sqlite'
    monkeypatch.setenv('JOBHUNT_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('JOBHUNT_DB', str(legacy))
    with sqlite3.connect(legacy) as c:
        c.executescript('''
        CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,name TEXT NOT NULL,password TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE agents(id TEXT PRIMARY KEY,user_id TEXT UNIQUE NOT NULL,name TEXT NOT NULL,stage TEXT NOT NULL DEFAULT 'resume',resume_text TEXT NOT NULL DEFAULT '',resume_name TEXT NOT NULL DEFAULT '',profile TEXT NOT NULL DEFAULT '{}',filters TEXT NOT NULL DEFAULT '{}',messages TEXT NOT NULL DEFAULT '[]',revision INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
        CREATE TABLE runs(id TEXT PRIMARY KEY,agent_id TEXT NOT NULL,status TEXT NOT NULL,started REAL NOT NULL,finished REAL,summary TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE jobs(id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,data TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL,UNIQUE(source,source_id));
        CREATE TABLE matches(agent_id TEXT NOT NULL,job_id TEXT NOT NULL,run_id TEXT NOT NULL,score REAL NOT NULL,reasons TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'new',PRIMARY KEY(agent_id,job_id));
        CREATE TABLE detail_backoff(job_id TEXT PRIMARY KEY,retry_at REAL NOT NULL);
        CREATE TABLE source_snapshots(cache_key TEXT PRIMARY KEY,source TEXT NOT NULL,fetched REAL NOT NULL,expires REAL NOT NULL,payload BLOB,error TEXT NOT NULL DEFAULT '',retry_at REAL NOT NULL DEFAULT 0);
        CREATE TABLE limits(key TEXT PRIMARY KEY,hits INTEGER NOT NULL,reset REAL NOT NULL);
        CREATE TABLE user_roles(user_id TEXT PRIMARY KEY,role TEXT NOT NULL);
        CREATE TABLE app_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE employer_directory(slug TEXT PRIMARY KEY,name TEXT NOT NULL,career_host TEXT NOT NULL DEFAULT '',source_key TEXT,status TEXT NOT NULL DEFAULT 'needs_verification',last_checked REAL,error TEXT NOT NULL DEFAULT '',job_count INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE employer_connections(source_key TEXT PRIMARY KEY,company TEXT NOT NULL,career_url TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE employer_submissions(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,company TEXT NOT NULL,url TEXT NOT NULL,notes TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'pending',admin_note TEXT NOT NULL DEFAULT '',source_key TEXT,created REAL NOT NULL,reviewed REAL,reviewed_by TEXT,UNIQUE(user_id,url));
        CREATE TABLE search_leases(run_id TEXT PRIMARY KEY,owner TEXT NOT NULL,expires REAL NOT NULL,attempts INTEGER NOT NULL);
        CREATE TABLE queue_outbox(run_id TEXT PRIMARY KEY,created REAL NOT NULL,delivered REAL,snapshot TEXT NOT NULL);
        ''')
        c.execute("INSERT INTO app_meta VALUES('schema_version','2')")
        c.execute("INSERT INTO app_meta VALUES('admin_bootstrap','done')")
        c.execute("INSERT INTO users VALUES('u1','keep@example.test','Keep','hash',1.0)")
        c.execute("INSERT INTO agents(id,user_id,name,created) VALUES('a1','u1','Agent',1.0)")
        c.execute("INSERT INTO runs(id,agent_id,status,started) VALUES('r1','a1','complete',1.0)")
        c.execute("INSERT INTO jobs VALUES('j1','ashby:openai','1','{\"id\":\"j1\"}',1.0,1.0)")
        c.execute("INSERT INTO matches VALUES('a1','j1','r1',90,'{}','saved')")
    with pytest.raises(RuntimeError, match='deploy_db.py init'):
        db.check_schema()
    db.init(interrupt_runs=False)
    db.check_schema()
    assert db.query("SELECT value FROM app_meta WHERE key='schema_version'")[0]['value'] == db.SCHEMA_VERSION
    assert db.query("SELECT email FROM users WHERE id='u1'")[0]['email'] == 'keep@example.test'
    assert db.query("SELECT id FROM agents WHERE id='a1'")
    assert db.query("SELECT id FROM jobs WHERE id='j1'")
    assert db.query("SELECT status FROM matches WHERE agent_id='a1' AND job_id='j1'")[0]['status'] == 'saved'
    assert db.query("SELECT name FROM sqlite_master WHERE type='table' AND name='source_health'")


@pytest.mark.parametrize('blob',[b'',b'a',b'ab',b'abc',b'\x00\xffcompressed snapshots\x80'])
def test_turso_accepts_unpadded_standard_base64(blob):
    import base64
    assert decode({'type':'blob','base64':base64.b64encode(blob).decode().rstrip('=')})==blob


def test_turso_rejects_malformed_blobs_without_exposing_data():
    for bad in ['a','private!payload',None]:
        with pytest.raises(sqlite3.DatabaseError,match='Unexpected Turso blob encoding'):
            decode({'type':'blob','base64':bad})
