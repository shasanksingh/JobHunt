import contextlib
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import uuid
from . import runtime

ROOT=Path(__file__).resolve().parents[1]
SCHEMA_VERSION='5'


def db_path():
    path=Path(os.environ.get('JOBHUNT_DB',str(ROOT/'.local/jobhunt.sqlite')))
    return path if path.is_absolute() else ROOT/path


@contextlib.contextmanager
def connection(transactional=True):
    if runtime.database_backend()=='turso':
        from .turso import Connection
        with Connection(os.environ['TURSO_DATABASE_URL'],os.environ['TURSO_AUTH_TOKEN'],transactional=transactional) as remote:
            yield remote
        return
    path=db_path();path.parent.mkdir(parents=True,exist_ok=True)
    local=sqlite3.connect(path,timeout=15)
    local.row_factory=sqlite3.Row
    local.execute('PRAGMA foreign_keys=ON')
    try:
        with local:yield local
    finally:local.close()


def check_schema():
    from .turso import TursoRequestError
    try:
        ready=query("SELECT value FROM app_meta WHERE key='schema_version'")
    except TursoRequestError:
        raise
    except sqlite3.Error:
        raise RuntimeError('Database is not initialized. Run tools/deploy_db.py init before deployment.') from None
    if not ready or ready[0]['value']!=SCHEMA_VERSION:
        raise RuntimeError(f'Database schema needs updating to version {SCHEMA_VERSION}. Run tools/deploy_db.py init before deployment.')
    try:
        query('SELECT 1 FROM source_health LIMIT 1')
        query('SELECT 1 FROM account_recovery LIMIT 1')
        query('SELECT 1 FROM password_events LIMIT 1')
        query('SELECT title,country_code,published_ts,is_active,missing_streak,company_key,valid_through_ts,exp_min,exp_max,exp_kind,location,workplace FROM jobs LIMIT 1')
        query('SELECT rowid,apply_url,has_detail FROM job_cards LIMIT 1')
        query('SELECT rowid FROM jobs_fts LIMIT 1')
    except TursoRequestError:
        raise
    except sqlite3.Error:
        raise RuntimeError(f'Database schema is missing required tables. Run tools/deploy_db.py init before deployment.') from None


def init(interrupt_runs=True):
    with connection(transactional=False) as db:
        if runtime.database_backend()=='sqlite':db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,name TEXT NOT NULL,password TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,expires REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires);
        CREATE TABLE IF NOT EXISTS agents(id TEXT PRIMARY KEY,user_id TEXT UNIQUE NOT NULL REFERENCES users(id) ON DELETE CASCADE,name TEXT NOT NULL,stage TEXT NOT NULL DEFAULT 'resume',resume_text TEXT NOT NULL DEFAULT '',resume_name TEXT NOT NULL DEFAULT '',profile TEXT NOT NULL DEFAULT '{}',filters TEXT NOT NULL DEFAULT '{}',messages TEXT NOT NULL DEFAULT '[]',revision INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,status TEXT NOT NULL,started REAL NOT NULL,finished REAL,summary TEXT NOT NULL DEFAULT '{}');
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_run ON runs(agent_id) WHERE status='running';
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,data TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL,UNIQUE(source,source_id));
        CREATE TABLE IF NOT EXISTS matches(agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,job_id TEXT NOT NULL REFERENCES jobs(id),run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,score REAL NOT NULL,reasons TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'new',PRIMARY KEY(agent_id,job_id));
        CREATE TABLE IF NOT EXISTS detail_backoff(job_id TEXT PRIMARY KEY,retry_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS source_snapshots(cache_key TEXT PRIMARY KEY,source TEXT NOT NULL,fetched REAL NOT NULL,expires REAL NOT NULL,payload BLOB,error TEXT NOT NULL DEFAULT '',retry_at REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS limits(key TEXT PRIMARY KEY,hits INTEGER NOT NULL,reset REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS user_roles(user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,role TEXT NOT NULL CHECK(role IN ('admin','user')));
        CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS employer_directory(slug TEXT PRIMARY KEY,name TEXT NOT NULL,career_host TEXT NOT NULL DEFAULT '',source_key TEXT,status TEXT NOT NULL DEFAULT 'needs_verification',last_checked REAL,error TEXT NOT NULL DEFAULT '',job_count INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS employer_connections(source_key TEXT PRIMARY KEY,company TEXT NOT NULL,career_url TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS employer_submissions(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,company TEXT NOT NULL,url TEXT NOT NULL,notes TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),admin_note TEXT NOT NULL DEFAULT '',source_key TEXT,created REAL NOT NULL,reviewed REAL,reviewed_by TEXT REFERENCES users(id),UNIQUE(user_id,url));
        CREATE INDEX IF NOT EXISTS submissions_status ON employer_submissions(status,created);
        CREATE TABLE IF NOT EXISTS search_leases(run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,owner TEXT NOT NULL,expires REAL NOT NULL,attempts INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS queue_outbox(run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,created REAL NOT NULL,delivered REAL,snapshot TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS account_recovery(user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,question TEXT NOT NULL,answer_hash TEXT NOT NULL,updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS password_events(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,actor_id TEXT REFERENCES users(id) ON DELETE SET NULL,method TEXT NOT NULL,created REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS jobs_source_seen ON jobs(source,last_seen);
        CREATE TABLE IF NOT EXISTS source_health(source_key TEXT PRIMARY KEY,identity_verified INTEGER NOT NULL DEFAULT 0,listing_detail_verified INTEGER NOT NULL DEFAULT 0,crawl_completeness TEXT NOT NULL DEFAULT 'unknown',failure_category TEXT,publication_date_available INTEGER,last_verified_at REAL,last_attempt_at REAL,observed_count INTEGER NOT NULL DEFAULT 0,authoritative_total INTEGER,notices TEXT NOT NULL DEFAULT '[]');


        ''')
        from . import job_index
        job_index.migrate(db)
        # One-time migration: preserve the sole existing local owner as administrator.
        if not db.execute("SELECT key FROM app_meta WHERE key='admin_bootstrap'").fetchone():
            owners=db.execute('SELECT id FROM users ORDER BY created LIMIT 2').fetchall()
            if len(owners)==1:db.execute("INSERT OR IGNORE INTO user_roles VALUES(?,'admin')",(owners[0]['id'],))
            db.execute("INSERT INTO app_meta VALUES('admin_bootstrap','done')")
        path=ROOT/'data/employers.json'
        if path.exists():
            employers=json.loads(path.read_text(encoding='utf-8'))['employers']
            db.executemany('INSERT OR IGNORE INTO employer_directory(slug,name,career_host) VALUES(?,?,?)',[(e['slug'],e['name'],e.get('career_host','')) for e in employers])
        if interrupt_runs and not runtime.queued():
            db.execute("UPDATE runs SET status='interrupted',finished=? WHERE status='running'",(time.time(),))
        clean_rows=[(encode(strip_execution_metrics(json.loads(row['summary']))),row['id']) for row in db.execute('SELECT id,summary FROM runs').fetchall()]
        db.executemany('UPDATE runs SET summary=? WHERE id=?',clean_rows)
        db.execute("INSERT INTO app_meta VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(SCHEMA_VERSION,))
        db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
        db.execute('DELETE FROM limits WHERE reset<?',(time.time(),))
    from . import employers
    employers.sync()


def strip_execution_metrics(value):
    if isinstance(value,dict):return {key:strip_execution_metrics(item) for key,item in value.items() if key not in {'elapsed_seconds','first_result_seconds','seconds','duration','duration_ms','elapsed_ms','execution_time','time'}}
    if isinstance(value,list):return [strip_execution_metrics(item) for item in value]
    return value


def uid(): return uuid.uuid4().hex
def encode(value): return json.dumps(value,ensure_ascii=False,separators=(',',':'))
def digest(value): return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password):
    salt=secrets.token_bytes(16)
    value=hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1,dklen=32)
    return salt.hex()+':'+value.hex()


def password_check(password,stored):
    try:
        salt,expected=stored.split(':')
        actual=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32)
        return secrets.compare_digest(actual.hex(),expected)
    except (ValueError,TypeError): return False


def query(sql,args=()):
    with connection(transactional=False) as db:return [dict(row) for row in db.execute(sql,args).fetchall()]


def execute(sql,args=()):
    with connection(transactional=False) as db:return db.execute(sql,args).rowcount


def throttle(key,limit,seconds):
    now=time.time()
    with connection() as db:
        row=db.execute('''INSERT INTO limits VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET hits=CASE WHEN reset<? THEN 1 ELSE hits+1 END,reset=CASE WHEN reset<? THEN ? ELSE reset END RETURNING hits''',(digest(key),now+seconds,now,now,now+seconds)).fetchone()
        return row['hits']<=limit


def agent(user_id):
    rows=query('SELECT * FROM agents WHERE user_id=?',(user_id,))
    if not rows:return None
    row=rows[0]
    for field in ['profile','filters','messages']:row[field]=json.loads(row[field])
    return row


def public_agent(row):
    if not row:return None
    result={key:value for key,value in row.items() if key not in ['user_id','resume_text']}
    result['messages']=[{**m,'text':__import__('re').sub(r'nvidia','AI service',m.get('text',''),flags=__import__('re').I)} for m in result['messages']]
    return result


def update_agent(agent_id,revision,**fields):
    allowed={'stage','resume_text','resume_name','profile','filters','messages'}
    if not fields or not set(fields)<=allowed:raise ValueError('Invalid update')
    args=[encode(v) if isinstance(v,(dict,list)) else v for v in fields.values()]
    sql='UPDATE agents SET '+','.join(key+'=?' for key in fields)+',revision=revision+1 WHERE id=? AND revision=?'
    return execute(sql,(*args,agent_id,revision))==1
