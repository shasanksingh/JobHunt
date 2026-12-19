import asyncio,copy,json,sqlite3,time
from datetime import datetime,timedelta,timezone
import httpx,pytest
from fastapi.testclient import TestClient
from app import db,service,enterprise,job_index,inventory,sources,source_cache
from app.main import app,ORIGIN
from app.models import Filters
from app.queue_worker import InventoryRequest


@pytest.fixture
def indexed(tmp_path,monkeypatch):
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','sqlite');monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'indexed.sqlite'))
    monkeypatch.setenv('SEARCH_BACKEND','local');monkeypatch.delenv('VERCEL',raising=False)
    db.init(interrupt_runs=False)
    return tmp_path/'indexed.sqlite'


def vacancy(identity='one',**changes):
    job=enterprise.generic_job('breezy:company','Example',identity,'GenAI Engineer','Bengaluru, India',
        'Requirements: 2-3 years of professional experience. Build and deploy RAG and LLM services using Python and FastAPI.',
        'https://example.breezy.hr/p/'+identity,(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat(),country_code='IN',workplace='hybrid')
    job.update(changes);return job


def search(client,**updates):
    filters=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=1,experience_min=1,experience_max=3,
                    include_related=False).model_copy(update=updates)
    return client.get('/api/catalog',params={'filters':filters.model_dump_json()})


def test_public_search_applies_exact_filters_and_never_crawls(indexed,monkeypatch):
    good=vacancy();other=[vacancy('old',published_at=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()),
        vacancy('abroad',location='Seattle, United States',country_code='US'),vacancy('senior',description='Requires 8 years of experience. Build LLM services in Python.'),
        vacancy('marketing',title='Marketing Manager',description='Build marketing campaigns. Our company uses AI tools.'),
        vacancy('unknown',published_at=None),vacancy('wrong-workplace',workplace='onsite')]
    service.store_jobs([good,*other],time.time())
    async def forbidden(*args,**kwargs):pytest.fail('Public search cannot perform network crawls or enqueue a search')
    monkeypatch.setattr(sources,'fetch_board',forbidden);monkeypatch.setattr(service,'search',forbidden)
    with TestClient(app,base_url=ORIGIN) as client:
        response=search(client,workplace='hybrid');assert response.status_code==200,response.text
        data=response.json();assert data['total']==1 and data['jobs'][0]['id']==good['id']
        assert not db.query('SELECT id FROM agents') and not db.query('SELECT id FROM runs')
        assert data['filters']['lookback_days']==1 and data['filters']['experience_max']==3
        assert search(client,workplace='onsite').json()['total']==1
        assert search(client,locations=['United States']).json()['total']==1
        assert search(client,lookback_days=7,workplace='hybrid').json()['total']==2
        assert search(client,required_skills=['Kubernetes']).json()['total']==0
        assert search(client,companies=['Unrelated']).json()['total']==0
        assert search(client,excluded_companies=['Example']).json()['total']==0
        assert search(client,compatible_only=True).status_code==401
        assert search(client,resume_match=True).status_code==401
        assert client.get('/api/catalog',params={'filters':'{bad'}).status_code==400
        assert client.get('/api/catalog',params={'filters':json.dumps({'experience_min':5,'experience_max':1})}).status_code==400
        assert client.patch('/api/jobs/'+good['id'],json={'status':'saved'},headers={'Origin':ORIGIN}).status_code==401


def test_fts_tracks_updates_deletes_and_literal_query_input(indexed):
    job=vacancy(description='Requires 2 years of experience. Build GenAI services with LangGraph and Python.')
    service.store_jobs([job],time.time())
    assert db.query("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH 'LangGraph'")
    job['description']='Requires 2 years of experience. Build GenAI services with FastAPI and Python.'
    service.store_jobs([job],time.time())
    assert not db.query("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH 'LangGraph'")
    assert db.query("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH 'FastAPI'")
    with TestClient(app,base_url=ORIGIN) as client:
        assert search(client,roles=['GenAI Engineer OR title:* \"']).status_code==200
    db.execute('DELETE FROM jobs WHERE id=?',(job['id'],))
    assert not db.query('SELECT rowid FROM jobs_fts')


def test_public_company_decks_have_exact_counts_and_compact_details(indexed):
    jobs=[vacancy(str(i),company='Company '+str(i%20),description='Build GenAI and RAG using Python. Requires 2 years of professional experience. '+('Public detail. '*300)) for i in range(45)]
    service.store_jobs(jobs,time.time())
    with TestClient(app,base_url=ORIGIN) as client:
        data=search(client).json();assert data['total']==45 and data['companies']==20 and data['total_pages']==2
        assert len({job['company'] for job in data['jobs']})==18
        assert all(len(job['description'])<=1200 and job['description_truncated'] for job in data['jobs'])
        row=data['jobs'][0];detail=client.get('/api/catalog/'+row['id']).json()['job']
        assert len(detail['description'])>1200 and detail['apply_url']==row['apply_url']
        filters=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=1,experience_min=1,experience_max=3)
        page2=client.get('/api/catalog',params={'filters':filters.model_dump_json(),'page':2}).json()
        assert page2['total']==45 and len({job['company'] for job in page2['jobs']})==2
        assert not {j['id'] for j in page2['jobs']}&{j['id'] for j in data['jobs']}


def test_public_index_is_not_limited_to_last_3000_rows(indexed):
    # A much older indexed vacancy can still be inside the selected posting window.
    jobs=[vacancy(str(i),title='Accounts Clerk',description='Requires 2 years of accounting experience.') for i in range(3005)]
    good=vacancy('wanted')
    service.store_jobs([good],1);service.store_jobs(jobs,time.time())
    with TestClient(app,base_url=ORIGIN) as client:
        data=search(client).json();assert data['total']==1 and data['jobs'][0]['id']==good['id']


def test_two_complete_misses_and_duplicate_cycles_do_not_delete_history(indexed):
    old,current,other=vacancy('old'),vacancy('present'),vacancy('other',source='breezy:other')
    service.store_jobs([old,current,other],time.time());key=old['source']
    for comp,errors in [('partial',0),('unknown',0),('complete',1)]:
        job_index.reconcile(key,[current['id']],'bad',completeness=comp,fetch_errors=errors)
    assert db.query('SELECT sum(missing_streak) AS n FROM jobs')[0]['n']==0
    job_index.reconcile(key,[current['id']],'first',completeness='complete')
    job_index.reconcile(key,[current['id']],'first',completeness='complete')
    assert db.query('SELECT missing_streak,is_active FROM jobs WHERE id=?',(old['id'],))[0]=={'missing_streak':1,'is_active':1}
    job_index.reconcile(key,[current['id']],'second',completeness='complete')
    assert db.query('SELECT missing_streak,is_active FROM jobs WHERE id=?',(old['id'],))[0]=={'missing_streak':2,'is_active':0}
    assert db.query('SELECT count(*) n FROM jobs')[0]['n']==3
    assert db.query('SELECT is_active FROM jobs WHERE id=?',(other['id'],))[0]['is_active']==1
    with TestClient(app,base_url=ORIGIN) as client:
        assert old['id'] not in {j['id'] for j in search(client).json()['jobs']}
    service.store_jobs([old],time.time())
    assert db.query('SELECT missing_streak,is_active FROM jobs WHERE id=?',(old['id'],))[0]=={'missing_streak':0,'is_active':1}


def test_queue_complete_inventory_reconciles_once_but_retry_errors_never_expire(indexed,monkeypatch):
    old=vacancy('old');present=vacancy('new');service.store_jobs([old],time.time())
    async def fetch(*args):return enterprise.Listings([copy.deepcopy(present)],completeness='complete')
    async def publish(*args,**kwargs):pass
    monkeypatch.setattr(source_cache,'fetch',fetch);monkeypatch.setattr(inventory,'publish',publish)
    for day in ['2026-12-13','2026-12-14']:
        request=InventoryRequest(source=old['source'],day=day)
        asyncio.run(inventory.refresh(request));asyncio.run(inventory.refresh(request))
    assert db.query('SELECT is_active FROM jobs WHERE id=?',(old['id'],))[0]['is_active']==0


@pytest.mark.parametrize('version',['2','3','4'])
def test_additive_migration_preserves_all_legacy_tables(indexed,monkeypatch,tmp_path,version):
    # Build a real old six-column jobs schema, not merely a changed version marker.
    with sqlite3.connect(indexed) as conn:
        schemas=conn.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'jobs_fts%' AND name!='sqlite_sequence'").fetchall()
    legacy=tmp_path/('legacy-'+version+'.sqlite')
    skip={'account_recovery','password_events'} if version in {'2','3'} else set()
    if version=='2':skip.add('source_health')
    with sqlite3.connect(legacy) as conn:
        for name,sql in schemas:
            if name in skip:continue
            if name=='jobs':sql='CREATE TABLE jobs(id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,data TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL,UNIQUE(source,source_id))'
            conn.execute(sql)
        conn.execute("INSERT INTO app_meta VALUES('schema_version',?)",(version,));conn.execute("INSERT INTO app_meta VALUES('admin_bootstrap','done')")
        conn.execute("INSERT INTO users VALUES('u','synthetic@example.test','Synthetic','test-hash',1)")
        conn.execute("INSERT INTO sessions VALUES('synthetic-session','u',9999999999)")
        conn.execute("INSERT INTO agents(id,user_id,name,resume_text,profile,filters,messages,created) VALUES('a','u','Fixture','SYNTHETIC RESUME','{}','{}','[]',1)")
        conn.execute("INSERT INTO runs VALUES('r','a','running',1,NULL,'{}')")
        job=vacancy();conn.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?)',(job['id'],job['source'],job['source_id'],db.encode(job),1,1))
        conn.execute("INSERT INTO matches VALUES('a',?,'r',95,'{}','saved')",(job['id'],))
        conn.execute("INSERT INTO user_roles VALUES('u','admin')")
        conn.execute("INSERT INTO employer_connections VALUES('breezy:example','Example','https://example.breezy.hr',1)")
        conn.execute("INSERT INTO employer_submissions(id,user_id,company,url,created) VALUES('s','u','Example','https://example.breezy.hr',1)")
        if version=='4':
            conn.execute("INSERT INTO account_recovery VALUES('u','nickname','synthetic-hash',1)")
            conn.execute("INSERT INTO password_events VALUES('e','u','u','admin',1)")
        names=['users','sessions','agents','runs','jobs','matches','user_roles','employer_connections','employer_submissions']
        if version=='4':names+=['account_recovery','password_events']
        before={name:(list(row[1] for row in conn.execute('PRAGMA table_info('+name+')')),conn.execute('SELECT * FROM '+name).fetchall()) for name in names}
    monkeypatch.setenv('JOBHUNT_DB',str(legacy));db.init(interrupt_runs=False);db.check_schema()
    with sqlite3.connect(legacy) as conn:
        for name,(columns,expected) in before.items():assert conn.execute('SELECT '+','.join(columns)+' FROM '+name).fetchall()==expected
        assert conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
    assert db.query("SELECT count(*) n FROM jobs_fts WHERE jobs_fts MATCH 'RAG'")[0]['n']==1
    assert db.query('SELECT count(*) n FROM source_health')[0]['n']>0
    db.init(interrupt_runs=False)
    assert db.query('SELECT count(*) n FROM jobs_fts')[0]['n']==1


def test_schema_five_requires_index_and_migration_repairs_a_missing_index(indexed):
    service.store_jobs([vacancy()],time.time());db.execute('DROP TABLE jobs_fts')
    with pytest.raises(RuntimeError,match='missing required'):db.check_schema()
    # Dropped FTS invalidates existing triggers during any job UPDATE; migration
    # must repair the index before it touches data on a repeated migration.
    db.init(interrupt_runs=False);db.check_schema()
    assert db.query('SELECT count(*) n FROM jobs_fts')[0]['n']==1


def test_confirmed_profile_filters_reject_incompatible_roles_without_widening(indexed):
    from test_app import register
    good,bad=vacancy('compatible'),vacancy('incompatible',description='Requires 3 years of experience. Build GenAI and RAG services using Python.')
    service.store_jobs([good,bad],time.time())
    with TestClient(app,base_url=ORIGIN) as client:
        register(client)
        person=client.get('/api/session').json()['user']
        db.execute('INSERT INTO agents(id,user_id,name,created,profile) VALUES(?,?,?,?,?)',('a',person['id'],'Fixture',time.time(),db.encode({'experience_years':2.2,'skills':['Python','RAG','FastAPI']})))
        data=search(client,compatible_only=True,resume_match=True).json()
        assert data['total']==1 and data['jobs'][0]['id']==good['id']
        assert data['filters']['experience_min']==1 and data['filters']['experience_max']==3
        assert data['filters']['compatible_only'] is True
        assert not db.query('SELECT id FROM runs')


def test_save_public_posting_after_login_needs_no_resume_or_search(indexed):
    from test_app import register
    job=vacancy();service.store_jobs([job],time.time())
    with TestClient(app,base_url=ORIGIN) as client:
        register(client)
        assert client.patch('/api/jobs/'+job['id'],json={'status':'saved'},headers={'Origin':ORIGIN}).status_code==200
        assert client.get('/api/jobs?status=saved').json()['total']==1
        agent=db.agent(client.get('/api/session').json()['user']['id'])
        assert agent['stage']=='resume' and agent['resume_text']==''
        assert len(db.query('SELECT id FROM agents'))==1
        client.post('/api/logout',json={},headers={'Origin':ORIGIN})
        assert search(client).json()['jobs'][0]['status']=='new'


def test_migration_over_libsql_http_includes_full_trigger_statements(tmp_path,monkeypatch):
    from test_deployment import LibsqlServer
    import app.turso as turso
    path=tmp_path/'wire-legacy.sqlite'
    job=vacancy()
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE app_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL); INSERT INTO app_meta VALUES('schema_version','3'); CREATE TABLE jobs(id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,data TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL,UNIQUE(source,source_id));")
        conn.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?)',(job['id'],job['source'],job['source_id'],db.encode(job),1,1))
    server=LibsqlServer(path)
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','turso');monkeypatch.setenv('TURSO_DATABASE_URL','libsql://test.turso.io');monkeypatch.setenv('TURSO_AUTH_TOKEN','test-only-token')
    monkeypatch.setenv('SEARCH_BACKEND','vercel')
    # Use the original facade, not the monkeypatched factory.
    from test_deployment import Connection as WireConnection
    monkeypatch.setattr(turso,'Connection',lambda url,token,**kw:WireConnection(url,token,transport=httpx.MockTransport(server.handle),**kw))
    try:
        db.init(interrupt_runs=False);db.check_schema()
        assert db.query("SELECT count(*) n FROM jobs_fts WHERE jobs_fts MATCH 'RAG'")[0]['n']==1
        job['description']='Build GenAI services using LangGraph. Requires 2 years of professional experience.'
        service.store_jobs([job],time.time())
        assert db.query("SELECT count(*) n FROM jobs_fts WHERE jobs_fts MATCH 'LangGraph'")[0]['n']==1
        job_index.reconcile(job['source'],[],'one',completeness='complete')
        job_index.reconcile(job['source'],[],'two',completeness='complete')
        assert db.query('SELECT is_active FROM jobs')[0]['is_active']==0
    finally:server.close()


def test_broad_sql_catalog_paginates_and_deduplicates_instead_of_loading_a_sample(indexed):
    jobs=[vacancy('broad-'+str(i),company='Company '+str(i%20)) for i in range(45)]
    duplicate=vacancy('duplicate',company=jobs[0]['company'],apply_url=jobs[0]['apply_url'])
    service.store_jobs([*jobs,duplicate],time.time())
    with TestClient(app,base_url=ORIGIN) as client:
        first=client.get('/api/catalog',params={'sort':'company'}).json()
        second=client.get('/api/catalog',params={'sort':'company','page':2}).json()
        assert first['total']==second['total']==45
        assert first['companies']==20 and first['total_pages']==2
        assert len({j['company'] for j in first['jobs']})==18 and len({j['company'] for j in second['jobs']})==2
        assert not {j['apply_url'] for j in first['jobs']}&{j['apply_url'] for j in second['jobs']}
        related=client.get('/api/catalog',params={'group':'related'}).json()
        assert related['total']==0 and related['total_all']==45 and related['match_counts']=={'exact':45,'related':0}


def test_inactive_jobs_remain_in_saved_history_but_not_current_results(indexed):
    from test_app import register
    job=vacancy();service.store_jobs([job],time.time())
    with TestClient(app,base_url=ORIGIN) as client:
        register(client)
        assert client.patch('/api/jobs/'+job['id'],json={'status':'saved'},headers={'Origin':ORIGIN}).status_code==200
        for cycle in ['first','second']:job_index.reconcile(job['source'],[],cycle,completeness='complete')
        assert client.get('/api/jobs').json()['total']==0
        history=client.get('/api/jobs?status=saved').json()
        assert history['total']==1 and history['jobs'][0]['status']=='saved' and not history['jobs'][0]['is_active']
        assert client.get('/api/catalog').json()['total']==0
        assert db.query('SELECT status FROM matches')[0]['status']=='saved'


def test_agent_index_keeps_active_postings_during_failed_refreshes(indexed):
    job=vacancy(published_at=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat())
    service.store_jobs([job],time.time()-2*86400)
    filters=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=7,experience_min=1,experience_max=3)
    assert len(service.recent_index(filters,[job['source']]))==1
    assert not service.recent_index(filters.model_copy(update={'lookback_days':1}),[job['source']])
    for cycle in ['one','two']:job_index.reconcile(job['source'],[],cycle,completeness='complete')
    assert not service.recent_index(filters,[job['source']])


def test_catalog_company_sql_prefilter_and_legacy_company_key_safety(indexed):
    from app import catalog
    stripe=vacancy('stripe-1',company='Stripe',title='Backend Engineer',description='Build Go and Python APIs with 2 years experience.')
    other=vacancy('other-1',company='OtherCorp',title='Backend Engineer',description='Build APIs with 2 years experience.')
    service.store_jobs([stripe,other],time.time())
    # Simulate a legacy row whose stored company_key column differs from Python company_key().
    db.execute("UPDATE jobs SET company_key='legacy-stripe-key' WHERE id=?",(stripe['id'],))
    data=catalog.structured_page(Filters(roles=[],lookback_days=30,experience_max=60),1,'fit','all',{},datetime.now(timezone.utc))
    assert data['total']==2 and len(data['jobs'])==2
    filtered=catalog.candidate_rows(Filters(roles=[],companies=['OtherCorp'],lookback_days=30,experience_max=60),datetime.now(timezone.utc))
    assert len(filtered)==1 and json.loads(filtered[0]['data'])['company']=='OtherCorp'
    with TestClient(app,base_url=ORIGIN) as client:
        res=client.get('/api/catalog',params={'filters':Filters(roles=[],companies=['OtherCorp'],lookback_days=30,experience_max=60).model_dump_json()})
        assert res.status_code==200 and res.json()['total']==1 and res.json()['jobs'][0]['company']=='OtherCorp'


def test_structured_page_uses_indexed_columns_and_backfills_legacy_rows(indexed,monkeypatch):
    from app import catalog
    a=vacancy('cov-a',company='Alpha',apply_url='https://example.test/same')
    dup=vacancy('cov-dup',company='Alpha',apply_url='https://example.test/same',published_at=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat())
    b=vacancy('cov-b',company='Beta',apply_url='https://example.test/b')
    service.store_jobs([a,dup,b],time.time())
    with db.connection() as conn:
        legacy=vacancy('cov-node',company='Gamma',description='')
        conn.execute('INSERT INTO jobs(id,source,source_id,data,first_seen,last_seen) VALUES(?,?,?,?,?,?)',(legacy['id'],legacy['source'],legacy['source_id'],db.encode(legacy),1,1))
        conn.execute('DELETE FROM job_cards')
        conn.execute("DELETE FROM app_meta WHERE key='job_cards_done'")
        job_index.migrate(conn)
    assert db.query('SELECT apply_url,has_detail FROM job_cards WHERE id=?',(legacy['id'],))[0]=={'apply_url':legacy['apply_url'],'has_detail':0}
    seen_sql=[];real_query=db.query
    def spy(sql,args=()):seen_sql.append(sql);return real_query(sql,args)
    monkeypatch.setattr(catalog.db,'query',spy)
    data=catalog.structured_page(Filters(roles=[],lookback_days=30,experience_max=60),1,'fit','all',{},datetime.now(timezone.utc))
    assert data['total']==2 and data['companies']==2 and len(data['jobs'])==2
    assert 'FROM job_cards' in seen_sql[0] and 'json_extract' not in seen_sql[0]
    assert 'FROM job_cards' in seen_sql[1] and 'json_extract' not in seen_sql[1]


def test_candidate_rows_two_stage_prefilters_before_loading_data(indexed,monkeypatch):
    from app import catalog
    match=vacancy('st-match',title='GenAI Engineer',location='Bengaluru, India',country_code='IN',description='Build RAG pipelines in Python with 2 years experience.')
    sales=vacancy('st-sales',title='Sales Manager',location='Bengaluru, India',country_code='IN',description='Sell GenAI LLM enterprise platforms; 2 years experience.')
    us=vacancy('st-us',title='GenAI Engineer',location='Remote, US',country_code='US',description='Build RAG pipelines in Python with 2 years experience.')
    senior=vacancy('st-senior',title='GenAI Engineer',location='Bengaluru, India',country_code='IN',description='Requires 6+ years experience building RAG pipelines in Python.',experience={'min':6.0,'max':8.0,'kind':'required','evidence':'Requires 6+ years experience'})
    service.store_jobs([match,sales,us,senior],time.time())
    seen=[];real_query=db.query
    def spy(sql,args=()):seen.append((sql,args));return real_query(sql,args)
    monkeypatch.setattr(catalog.db,'query',spy)
    filters=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=30,experience_min=0,experience_max=10,compatible_only=True)
    rows=catalog.candidate_rows(filters,datetime.now(timezone.utc),profile={'experience_years':2.2})
    assert len(rows)==1 and json.loads(rows[0]['data'])['id']==match['id']
    assert len(seen)==2 and 'j.data' not in seen[0][0]
    assert json.loads(seen[1][1][0])==[match['id']]
