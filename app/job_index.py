"""Versioned public-job search projection. No account or resume data is indexed."""
import json
from . import db

BACKFILL_PAGE_SIZE=1000

COLUMNS={
 'title':"TEXT NOT NULL DEFAULT ''",'company':"TEXT NOT NULL DEFAULT ''",
 'company_key':"TEXT NOT NULL DEFAULT ''",'country_code':"TEXT NOT NULL DEFAULT ''",'location':"TEXT NOT NULL DEFAULT ''",
 'workplace':"TEXT NOT NULL DEFAULT ''",'skills':"TEXT NOT NULL DEFAULT ''",
 'exp_min':'REAL','exp_max':'REAL','exp_kind':"TEXT NOT NULL DEFAULT 'unknown'",
 'published_at':'TEXT','published_ts':'REAL','valid_through':'TEXT','valid_through_ts':'REAL',
 'is_active':'INTEGER NOT NULL DEFAULT 1','missing_streak':'INTEGER NOT NULL DEFAULT 0'}


def migrate(conn):
    present={r['name'] for r in conn.execute('PRAGMA table_info(jobs)').fetchall()}
    changed=not set(COLUMNS)<=present
    for name,kind in COLUMNS.items():
        if name not in present:conn.execute('ALTER TABLE jobs ADD COLUMN '+name+' '+kind)
    prior=conn.execute("SELECT value FROM app_meta WHERE key='job_projection'").fetchone()
    if changed or not prior or prior['value']!='5':
        # Only public vacancy JSON is projected; original JSON and all relationships remain intact.
        data="CASE WHEN json_valid(data) THEN data ELSE '{}' END"
        fields={key:"COALESCE(json_extract("+data+",'$."+key+"'),'')" for key in ['title','company','country_code','location','workplace']}
        fields.update(exp_min="json_extract("+data+",'$.experience.min')",exp_max="json_extract("+data+",'$.experience.max')",
                      exp_kind="COALESCE(json_extract("+data+",'$.experience.kind'),'unknown')",
                      skills="COALESCE((SELECT group_concat(value,' ') FROM json_each("+data+",'$.skills')),'')")
        for key in ['published_at','valid_through']:
            fields[key]="json_extract("+data+",'$."+key+"')"
            fields[key.replace('_at','_ts') if key=='published_at' else 'valid_through_ts']="(julianday(json_extract("+data+",'$."+key+"'))-2440587.5)*86400.0"
        checkpoint_key='job_projection_backfill_v5'
        checkpoint=conn.execute('SELECT value FROM app_meta WHERE key=?',(checkpoint_key,)).fetchone()
        try:state=json.loads(checkpoint['value']) if checkpoint else {}
        except (ValueError,TypeError):state={}
        if not isinstance(state,dict):state={}
        resumable=not changed and state.get('version')==5 and isinstance(state.get('after'),str)
        if not resumable:
            conn.execute('UPDATE jobs SET '+','.join(key+'='+value for key,value in fields.items()))
            state={'version':5,'after':''}
            conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (checkpoint_key,json.dumps(state)))
        # Old adapters occasionally mistook company age for required experience.
        # Recompute the projection with the same title/body parser used at search
        # time, without changing any original JSON or private account records.
        from .parsing import job_experience
        from .matching import company_key
        after=state['after']
        while True:
            # Transfer only the public fields required by the parser, not the
            # complete connector payload. Larger bounded pages reduce WAN round trips.
            rows=conn.execute("""SELECT id,json_object(
                'title',COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.title'),''),
                'company',COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.company'),''),
                'description',COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.description'),'')) AS data
                FROM jobs WHERE id>? ORDER BY id LIMIT ?""",(after,BACKFILL_PAGE_SIZE)).fetchall()
            if not rows:break
            updates=[]
            for row in rows:
                try:job=json.loads(row['data'])
                except (ValueError,TypeError):continue
                if not isinstance(job,dict):continue
                exp=job_experience(job)
                updates.append((exp['min'],exp['max'],exp['kind'],company_key(job.get('company','')),row['id']))
            # One atomic SQL statement per page, rather than one durable
            # remote commit per vacancy. The checkpoint advances only after
            # success; an ambiguous response safely replays the same page.
            if updates:
                conn.execute('''WITH projection AS (
                    SELECT json_extract(value,'$[0]') AS exp_min,
                           json_extract(value,'$[1]') AS exp_max,
                           json_extract(value,'$[2]') AS exp_kind,
                           json_extract(value,'$[3]') AS company_key,
                           json_extract(value,'$[4]') AS id
                    FROM json_each(?)
                ) UPDATE jobs SET exp_min=projection.exp_min,exp_max=projection.exp_max,
                    exp_kind=projection.exp_kind,company_key=projection.company_key
                    FROM projection WHERE jobs.id=projection.id''',(json.dumps(updates),))
            after=rows[-1]['id']
            conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (checkpoint_key,json.dumps({'version':5,'after':after})))
    for name,cols in {'jobs_active_published':'is_active,published_ts','jobs_country_published':'country_code,is_active,published_ts',
                      'jobs_workplace_published':'workplace,is_active,published_ts','jobs_experience':'is_active,exp_min',
                      'jobs_company':'company COLLATE NOCASE,is_active,published_ts','jobs_company_key':'company_key,is_active,published_ts'}.items():
        conn.execute('CREATE INDEX IF NOT EXISTS '+name+' ON jobs('+cols+')')
    exists=conn.execute("SELECT 1 FROM sqlite_master WHERE name='jobs_fts'").fetchone()
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(title,skills,description,tokenize='unicode61 remove_diacritics 2')")
    except Exception as error:
        raise RuntimeError('Schema 5 requires SQLite/libSQL FTS5. Use a Turso libSQL database, not the experimental TursoDB engine. Schema readiness was not advanced.') from error
    if not exists or changed or not prior or prior['value']!='5':
        fts_key='job_fts_backfill_v5'
        checkpoint=conn.execute('SELECT value FROM app_meta WHERE key=?',(fts_key,)).fetchone()
        try:state=json.loads(checkpoint['value']) if checkpoint else {}
        except (ValueError,TypeError):state={}
        if not isinstance(state,dict):state={}
        if exists and not changed and not checkpoint:
            # A timed-out full INSERT can finish on the server. Adopt it only
            # after exact public-content comparison, never on row count alone.
            counts=conn.execute('SELECT (SELECT COUNT(*) FROM jobs) AS jobs,(SELECT COUNT(*) FROM jobs_fts_content) AS content').fetchone()
            if counts['jobs']==counts['content']:
                mismatch=conn.execute("""SELECT 1 FROM jobs AS j LEFT JOIN jobs_fts_content AS f ON f.id=j.rowid
                    WHERE f.id IS NULL OR f.c0 IS NOT j.title OR f.c1 IS NOT j.skills
                    OR f.c2 IS NOT COALESCE(json_extract(CASE WHEN json_valid(j.data) THEN j.data ELSE '{}' END,'$.description'),'')
                    LIMIT 1""").fetchone()
                if not mismatch:
                    last=conn.execute('SELECT COALESCE(MAX(rowid),0) AS last FROM jobs').fetchone()['last']
                    state={'version':5,'after':last}
        if not exists or changed or state.get('version')!=5 or type(state.get('after')) is not int:
            conn.execute('DELETE FROM jobs_fts')
            first=conn.execute('SELECT COALESCE(MIN(rowid),0)-1 AS before_first FROM jobs').fetchone()['before_first']
            state={'version':5,'after':first}
            conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (fts_key,json.dumps(state)))
        after=state['after']
        while True:
            end=conn.execute('SELECT MAX(rowid) AS last FROM (SELECT rowid FROM jobs WHERE rowid>? ORDER BY rowid LIMIT ?)',
                             (after,BACKFILL_PAGE_SIZE)).fetchone()['last']
            if end is None:break
            # FTS5 REPLACE makes a lost checkpoint safe to replay. Keep the
            # descriptions inside the database rather than downloading them.
            conn.execute("""INSERT OR REPLACE INTO jobs_fts(rowid,title,skills,description)
                SELECT rowid,title,skills,COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.description'),'')
                FROM jobs WHERE rowid>? AND rowid<=?""",(after,end))
            after=end
            conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (fts_key,json.dumps({'version':5,'after':after})))
    # execute each complete trigger separately: the HTTP driver's script splitter is intentionally simple.
    revision="INSERT INTO app_meta(key,value) VALUES('catalog_revision','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1;"
    for event in ['INSERT','UPDATE','DELETE']:
        name='jobs_search_'+event.lower()
        if event=='INSERT':body="INSERT INTO jobs_fts(rowid,title,skills,description) VALUES(new.rowid,new.title,new.skills,COALESCE(json_extract(new.data,'$.description'),''));"
        elif event=='DELETE':body='DELETE FROM jobs_fts WHERE rowid=old.rowid;'
        else:body="DELETE FROM jobs_fts WHERE rowid=old.rowid; INSERT INTO jobs_fts(rowid,title,skills,description) VALUES(new.rowid,new.title,new.skills,COALESCE(json_extract(new.data,'$.description'),''));"
        event_sql='UPDATE OF data,title,skills' if event=='UPDATE' else event
        conn.execute('CREATE TRIGGER IF NOT EXISTS '+name+' AFTER '+event_sql+' ON jobs BEGIN '+body+revision+' END')
    conn.execute("INSERT INTO app_meta VALUES('job_projection','5') ON CONFLICT(key) DO UPDATE SET value='5'")
    conn.execute("DELETE FROM app_meta WHERE key IN ('job_projection_backfill_v5','job_fts_backfill_v5')")
    if not {'source','last_seen'}<=present:return
    conn.execute("""CREATE TABLE IF NOT EXISTS job_cards(
        rowid INTEGER PRIMARY KEY,id TEXT UNIQUE NOT NULL,source TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',company TEXT NOT NULL DEFAULT '',
        company_key TEXT NOT NULL DEFAULT '',country_code TEXT NOT NULL DEFAULT '',
        location TEXT NOT NULL DEFAULT '',workplace TEXT NOT NULL DEFAULT '',
        exp_min REAL,exp_max REAL,exp_kind TEXT NOT NULL DEFAULT 'unknown',
        published_ts REAL,valid_through_ts REAL,apply_url TEXT NOT NULL DEFAULT '',
        has_detail INTEGER NOT NULL DEFAULT 1,is_active INTEGER NOT NULL DEFAULT 1,
        last_seen REAL NOT NULL)""")
    cards_done=conn.execute("SELECT value FROM app_meta WHERE key='job_cards_done'").fetchone()
    if not cards_done or cards_done['value']!='1':
        cards_key='job_cards_backfill_v1'
        checkpoint=conn.execute('SELECT value FROM app_meta WHERE key=?',(cards_key,)).fetchone()
        try:cstate=json.loads(checkpoint['value']) if checkpoint else {}
        except (ValueError,TypeError):cstate={}
        if not isinstance(cstate,dict):cstate={}
        if type(cstate.get('after')) is not int:
            first=conn.execute('SELECT COALESCE(MIN(rowid),0)-1 AS before_first FROM jobs').fetchone()['before_first']
            cstate={'after':first}
            conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (cards_key,json.dumps(cstate)))
        after=cstate['after']
        while True:
            end=conn.execute('SELECT MAX(rowid) AS last FROM (SELECT rowid FROM jobs WHERE rowid>? ORDER BY rowid LIMIT ?)',
                             (after,BACKFILL_PAGE_SIZE*2)).fetchone()['last']
            if end is None:break
            conn.execute("""INSERT OR REPLACE INTO job_cards(
                    rowid,id,source,title,company,company_key,country_code,location,workplace,
                    exp_min,exp_max,exp_kind,published_ts,valid_through_ts,apply_url,has_detail,is_active,last_seen)
                SELECT rowid,id,source,title,company,company_key,country_code,location,workplace,
                    exp_min,exp_max,exp_kind,published_ts,valid_through_ts,
                    COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.apply_url'),''),
                    CASE WHEN length(COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.description'),''))>0
                        AND COALESCE(json_extract(CASE WHEN json_valid(data) THEN data ELSE '{}' END,'$.needs_details'),0)=0 THEN 1 ELSE 0 END,
                    is_active,last_seen
                FROM jobs WHERE rowid>? AND rowid<=?""",(after,end))
            after=end
            conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                         (cards_key,json.dumps({'after':after})))
        conn.execute("INSERT INTO app_meta(key,value) VALUES('job_cards_done','1') ON CONFLICT(key) DO UPDATE SET value='1'")
        conn.execute('DELETE FROM app_meta WHERE key=?',(cards_key,))
    for name,cols in {
        'job_cards_browse':'is_active,has_detail,published_ts,valid_through_ts,exp_min,exp_kind,workplace,company_key,apply_url,id',
        'job_cards_india':'country_code,is_active,has_detail,published_ts,valid_through_ts,exp_min,exp_kind,workplace,company_key,apply_url,id',
        'job_cards_source':'source,is_active,published_ts',
    }.items():
        conn.execute('CREATE INDEX IF NOT EXISTS '+name+' ON job_cards('+cols+')')
    card_values="""VALUES(new.rowid,new.id,new.source,new.title,new.company,new.company_key,new.country_code,new.location,new.workplace,
        new.exp_min,new.exp_max,new.exp_kind,new.published_ts,new.valid_through_ts,
        COALESCE(json_extract(CASE WHEN json_valid(new.data) THEN new.data ELSE '{}' END,'$.apply_url'),''),
        CASE WHEN length(COALESCE(json_extract(CASE WHEN json_valid(new.data) THEN new.data ELSE '{}' END,'$.description'),''))>0
            AND COALESCE(json_extract(CASE WHEN json_valid(new.data) THEN new.data ELSE '{}' END,'$.needs_details'),0)=0 THEN 1 ELSE 0 END,
        new.is_active,new.last_seen);"""
    card_cols='rowid,id,source,title,company,company_key,country_code,location,workplace,exp_min,exp_max,exp_kind,published_ts,valid_through_ts,apply_url,has_detail,is_active,last_seen'
    for name in ['jobs_cards_insert','jobs_cards_update','jobs_cards_delete']:
        conn.execute('DROP TRIGGER IF EXISTS '+name)
    for event in ['INSERT','UPDATE','DELETE']:
        cname='jobs_cards_'+event.lower()
        if event=='DELETE':cbody='DELETE FROM job_cards WHERE rowid=old.rowid;'
        elif event=='INSERT':cbody='DELETE FROM job_cards WHERE rowid=new.rowid OR id=new.id; INSERT INTO job_cards('+card_cols+') '+card_values
        else:cbody='DELETE FROM job_cards WHERE rowid=old.rowid OR rowid=new.rowid OR id=new.id; INSERT INTO job_cards('+card_cols+') '+card_values
        conn.execute('CREATE TRIGGER '+cname+' AFTER '+event+' ON jobs BEGIN '+cbody+' END')


def reconcile(source,seen_ids,cycle,*,completeness,fetch_errors=0):
    """An absence counts once per complete, error-free source cycle. Never delete history."""
    if completeness!='complete' or fetch_errors:return 0
    seen=json.dumps(sorted(set(seen_ids)))
    key='reconciled:'+db.digest(source+'\n'+cycle)
    with db.connection() as conn:
        receipt=conn.execute('INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING RETURNING key',(key,'complete')).fetchone()
        if not receipt:return 0
        conn.execute("UPDATE jobs SET missing_streak=0,is_active=1 WHERE source=? AND id IN (SELECT value FROM json_each(?))",(source,seen))
        result=conn.execute("UPDATE jobs SET missing_streak=missing_streak+1,is_active=CASE WHEN missing_streak+1>=2 THEN 0 ELSE 1 END WHERE source=? AND is_active=1 AND id NOT IN (SELECT value FROM json_each(?))",(source,seen))
        return result.rowcount
