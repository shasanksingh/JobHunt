"""Regression coverage for bounded, resumable public-job projection writes."""
import json
import sqlite3
import pytest
from app import job_index,parsing


@pytest.mark.parametrize('failure',['next_page','checkpoint'])
def test_backfill_resumes_without_resetting_completed_projection(tmp_path,monkeypatch,failure):
    monkeypatch.setattr(job_index,'BACKFILL_PAGE_SIZE',250)
    raw=sqlite3.connect(tmp_path/'resume.sqlite',isolation_level=None)
    raw.row_factory=sqlite3.Row
    raw.executescript("CREATE TABLE app_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE jobs(id TEXT PRIMARY KEY,data TEXT NOT NULL);")
    for n in range(600):
        job={'title':'AI Engineer','company':'Example Ltd','description':'Requires 2-3 years of professional experience with Python and RAG.',
             'skills':['Python','RAG'],'experience':{'min':30,'max':None,'kind':'required'}}
        raw.execute('INSERT INTO jobs VALUES(?,?)',(f'{n:04d}',json.dumps(job)))
    class Interrupted:
        batches=0
        failed=False
        def execute(self,sql,args=()):
            if sql.startswith('WITH projection'):
                self.batches+=1
                if failure=='next_page' and self.batches==2 and not self.failed:
                    self.failed=True
                    raise sqlite3.OperationalError('Synthetic interruption')
            if failure=='checkpoint' and self.batches==1 and 'INSERT INTO app_meta(key,value)' in sql and not self.failed:
                self.failed=True
                raise sqlite3.OperationalError('Synthetic checkpoint interruption')
            return raw.execute(sql,args)
    broken=Interrupted()
    with pytest.raises(sqlite3.OperationalError,match='Synthetic'):
        job_index.migrate(broken)
    assert raw.execute("SELECT count(*) FROM jobs WHERE exp_min=2").fetchone()[0]==250
    state=json.loads(raw.execute("SELECT value FROM app_meta WHERE key='job_projection_backfill_v5'").fetchone()[0])
    assert state['after']==('0249' if failure=='next_page' else '')
    assert not raw.execute("SELECT 1 FROM app_meta WHERE key='job_projection'").fetchone()
    before=[tuple(r) for r in raw.execute('SELECT id,data FROM jobs ORDER BY id')]
    statements=[]
    class Resuming:
        def execute(self,sql,args=()):
            statements.append(sql)
            return raw.execute(sql,args)
    calls=[]
    original=parsing.job_experience
    def parse(job):
        calls.append(1)
        return original(job)
    monkeypatch.setattr(parsing,'job_experience',parse)
    job_index.migrate(Resuming())
    assert len(calls)==(350 if failure=='next_page' else 600)
    assert not any(sql.startswith('UPDATE jobs SET title=') for sql in statements)
    assert sum(sql.startswith('WITH projection') for sql in statements)==(2 if failure=='next_page' else 3)
    assert raw.execute("SELECT count(*) FROM jobs WHERE exp_min=2 AND exp_max=3 AND company_key<>''").fetchone()[0]==600
    assert raw.execute('SELECT count(*) FROM jobs_fts').fetchone()[0]==600
    assert [tuple(r) for r in raw.execute('SELECT id,data FROM jobs ORDER BY id')]==before
    assert not raw.execute("SELECT 1 FROM app_meta WHERE key='job_projection_backfill_v5'").fetchone()
    assert raw.execute("SELECT value FROM app_meta WHERE key='job_projection'").fetchone()[0]=='5'
    raw.close()


@pytest.mark.parametrize('failure',['next_page','checkpoint'])
def test_fts_population_resumes_without_duplicate_terms(tmp_path,monkeypatch,failure):
    monkeypatch.setattr(job_index,'BACKFILL_PAGE_SIZE',250)
    raw=sqlite3.connect(tmp_path/'fts-resume.sqlite',isolation_level=None)
    raw.row_factory=sqlite3.Row
    raw.executescript("CREATE TABLE app_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE jobs(id TEXT PRIMARY KEY,data TEXT NOT NULL);")
    for n in range(600):
        raw.execute('INSERT INTO jobs VALUES(?,?)',(f'{n:04d}',json.dumps({'title':'AI Engineer','company':'Example','description':'Requires 2 years of experience with Python and RAG.'})))
    class Interrupted:
        batches=0
        failed=False
        def execute(self,sql,args=()):
            if sql.startswith('INSERT OR REPLACE INTO jobs_fts'):
                self.batches+=1
                if failure=='next_page' and self.batches==2 and not self.failed:
                    self.failed=True
                    raise sqlite3.OperationalError('Synthetic FTS interruption')
            if failure=='checkpoint' and self.batches==1 and args and args[0]=='job_fts_backfill_v5' and sql.startswith('INSERT') and not self.failed:
                self.failed=True
                raise sqlite3.OperationalError('Synthetic FTS checkpoint interruption')
            return raw.execute(sql,args)
    with pytest.raises(sqlite3.OperationalError,match='Synthetic FTS'):
        job_index.migrate(Interrupted())
    assert raw.execute('SELECT count(*) FROM jobs_fts').fetchone()[0]==250
    assert not raw.execute("SELECT 1 FROM app_meta WHERE key='job_projection'").fetchone()
    statements=[]
    class Resuming:
        def execute(self,sql,args=()):
            statements.append(sql)
            return raw.execute(sql,args)
    job_index.migrate(Resuming())
    assert 'DELETE FROM jobs_fts' not in statements
    assert sum(sql.startswith('INSERT OR REPLACE INTO jobs_fts') for sql in statements)==(2 if failure=='next_page' else 3)
    assert raw.execute("SELECT count(*) FROM jobs_fts WHERE jobs_fts MATCH 'RAG'").fetchone()[0]==600
    raw.execute("INSERT INTO jobs_fts(jobs_fts) VALUES('integrity-check')")
    assert not raw.execute("SELECT 1 FROM app_meta WHERE key IN ('job_fts_backfill_v5','job_projection_backfill_v5')").fetchone()
    raw.close()


@pytest.mark.parametrize('stale',[False,True])
def test_completed_fts_after_lost_response_is_reused_only_if_exact(tmp_path,stale):
    raw=sqlite3.connect(tmp_path/'completed.sqlite',isolation_level=None)
    raw.row_factory=sqlite3.Row
    raw.executescript("CREATE TABLE app_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE jobs(id TEXT PRIMARY KEY,data TEXT NOT NULL);")
    job={'title':'AI Engineer','company':'Example','description':'Requires 2 years of experience with Python and RAG.'}
    raw.execute('INSERT INTO jobs VALUES(?,?)',('one',json.dumps(job)))
    job_index.migrate(raw)
    raw.execute("DELETE FROM app_meta WHERE key='job_projection'")
    raw.execute("INSERT INTO app_meta VALUES('job_projection_backfill_v5',?)",(json.dumps({'version':5,'after':'one'}),))
    if stale:raw.execute("INSERT OR REPLACE INTO jobs_fts(rowid,title,skills,description) VALUES(1,'Wrong title','','Old text')")
    statements=[]
    class Observed:
        def execute(self,sql,args=()):
            statements.append(sql)
            return raw.execute(sql,args)
    job_index.migrate(Observed())
    assert ('DELETE FROM jobs_fts' in statements)==stale
    assert raw.execute("SELECT count(*) FROM jobs_fts WHERE jobs_fts MATCH 'RAG'").fetchone()[0]==1
    raw.execute("INSERT INTO jobs_fts(jobs_fts) VALUES('integrity-check')")
    raw.close()
