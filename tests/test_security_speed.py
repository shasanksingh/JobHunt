"""Security recovery and index-first search regressions, with isolated databases."""
import asyncio
import copy
import json
import time
from datetime import datetime,timezone,timedelta
import pytest
from fastapi.testclient import TestClient
from app import db,service,sources,runtime,search_queue,source_cache
from app.main import app,ORIGIN
from app.models import Filters

HEADERS={'Origin':ORIGIN}
PASSWORD='A unique example phrase 123!'
NEW_PASSWORD='A different unique phrase 456!'

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'isolated.sqlite'))
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','sqlite')
    monkeypatch.setenv('SEARCH_BACKEND','local')
    with TestClient(app,base_url=ORIGIN) as c:yield c


def account(client,email='alex@example.test',**changes):
    values=dict(email=email,name='Alex',password=PASSWORD,password_confirm=PASSWORD,recovery_question='nickname',recovery_answer='Silver comet')
    values.update(changes)
    return client.post('/api/register',json=values,headers=HEADERS)


def login(client,email,password):
    return client.post('/api/login',json={'email':email,'password':password},headers=HEADERS)


def recovery(email='alex@example.test',**changes):
    values=dict(email=email,password=NEW_PASSWORD,password_confirm=NEW_PASSWORD,recovery_question='nickname',recovery_answer='  SILVER   comet ')
    values.update(changes)
    return values


def test_confirmation_strength_question_validation_and_answer_hashing(client):
    assert account(client,password_confirm='Something different 123!').status_code==422
    assert account(client,password='aaaaaaaaaaaa',password_confirm='aaaaaaaaaaaa').status_code==422
    assert account(client,recovery_question='not-a-question').status_code==422
    assert account(client).status_code==200
    row=db.query('SELECT * FROM account_recovery')[0]
    assert 'silver' not in row['answer_hash'].lower()
    assert db.password_check('silver comet',row['answer_hash'])
    session=client.get('/api/session').json()
    assert session['user']['recovery_configured']==1
    assert 'answer_hash' not in json.dumps(session) and 'Silver comet' not in json.dumps(session)
    assert len(client.get('/api/recovery/questions').json()['questions'])==5


def test_recovery_normalizes_answers_revokes_sessions_and_preserves_account(client):
    assert account(client).status_code==200
    uid=db.query('SELECT id FROM users')[0]['id']
    client.post('/api/agent',json={'name':'Saved agent'},headers=HEADERS)
    assert client.post('/api/password/forgot',json=recovery(),headers=HEADERS).status_code==200
    assert client.get('/api/agent').status_code==401
    assert login(client,'alex@example.test',PASSWORD).status_code==401
    assert login(client,'alex@example.test',NEW_PASSWORD).status_code==200
    assert db.query('SELECT id FROM users')[0]['id']==uid
    assert client.get('/api/agent').json()['agent']['name']=='Saved agent'
    assert db.query('SELECT method FROM password_events')[0]['method']=='recovery'


def test_recovery_wrong_answer_unknown_account_and_limits(client):
    account(client)
    wrong=client.post('/api/password/forgot',json=recovery(recovery_answer='Wrong answer'),headers=HEADERS)
    unknown=client.post('/api/password/forgot',json=recovery(email='absent@example.test',recovery_answer='Wrong answer'),headers=HEADERS)
    assert wrong.status_code==unknown.status_code==400 and wrong.json()==unknown.json()
    assert client.post('/api/password/forgot',json=recovery(recovery_question='trip'),headers=HEADERS).status_code==400
    for _ in range(3):client.post('/api/password/forgot',json=recovery(recovery_answer='Wrong answer'),headers=HEADERS)
    assert client.post('/api/password/forgot',json=recovery(),headers=HEADERS).status_code==429
    assert login(client,'alex@example.test',PASSWORD).status_code==200


def test_existing_account_sets_recovery_with_current_password(client):
    uid=db.uid()
    db.execute('INSERT INTO users VALUES(?,?,?,?,?)',(uid,'old@example.test','Existing',db.password_hash(PASSWORD),time.time()))
    login(client,'old@example.test',PASSWORD)
    assert client.get('/api/session').json()['user']['recovery_configured']==0
    data=dict(current_password='Wrong password 123',recovery_question='trip',recovery_answer='Mountain trail')
    assert client.put('/api/account/recovery',json=data,headers=HEADERS).status_code==400
    data['current_password']=PASSWORD
    assert client.put('/api/account/recovery',json=data,headers=HEADERS).status_code==200
    assert client.post('/api/password/forgot',json=recovery(email='old@example.test',recovery_question='trip',recovery_answer='MOUNTAIN trail'),headers=HEADERS).status_code==200


def test_admin_reset_requires_role_and_reauthentication(client):
    account(client,'admin@example.test');admin=db.query('SELECT id FROM users')[0]['id']
    account(client,'target@example.test');target=db.query('SELECT id FROM users WHERE email=?',('target@example.test',))[0]['id']
    target_cookie=client.cookies.get('jobhunt_session')
    data=dict(email='target@example.test',password=NEW_PASSWORD,password_confirm=NEW_PASSWORD,current_password=PASSWORD)
    assert client.post('/api/admin/password/reset',json=data,headers=HEADERS).status_code==403
    db.execute("INSERT INTO user_roles VALUES(?,'admin')",(admin,))
    login(client,'admin@example.test',PASSWORD)
    assert client.post('/api/admin/password/reset',json={**data,'current_password':'Incorrect current 123'},headers=HEADERS).status_code==400
    assert client.post('/api/admin/password/reset',json=data,headers=HEADERS).status_code==200
    assert not db.query('SELECT token_hash FROM sessions WHERE token_hash=?',(db.digest(target_cookie),))
    assert client.get('/api/session').json()['user']['id']==admin
    assert login(client,'target@example.test',NEW_PASSWORD).status_code==200
    assert not db.query('SELECT role FROM user_roles WHERE user_id=?',(target,))
    assert db.query('SELECT actor_id FROM password_events')[0]['actor_id']==admin


def test_recovery_cross_origin_denied(client):
    account(client)
    assert client.post('/api/password/forgot',json=recovery(),headers={'Origin':'https://unrelated.example'}).status_code==403


def index_job(identity='aligned',title='AI Engineer',age=0):
    return sources.normalize('ashby:openai',{'id':identity,'title':title,'location':'Bengaluru, India','workplaceType':'Remote','descriptionPlain':'Minimum 2 years experience in Python, AWS, FastAPI and RAG. Build production LLM retrieval services with LangGraph.','publishedAt':(datetime.now(timezone.utc)-timedelta(days=age)).isoformat(),'jobUrl':'https://jobs.ashbyhq.com/openai/'+identity,'applyUrl':'https://jobs.ashbyhq.com/openai/'+identity+'/application','isListed':True})


def test_index_matches_visible_before_queue_publish_and_filters_stay_strict(client,monkeypatch):
    account(client)
    client.post('/api/agent',json={'name':'Quick search'},headers=HEADERS)
    uid=client.get('/api/session').json()['user']['id'];agent=db.agent(uid)
    filters=Filters(roles=['AI Engineer'],locations=['India'],source_scope='selected',sources=['ashby:openai'],lookback_days=1,discover_companies=False,compatible_only=True)
    profile={'skills':['Python','AWS','RAG','LangGraph','FastAPI'],'experience_years':2.1,'headline':'AI Engineer'}
    db.update_agent(agent['id'],agent['revision'],stage='ready',profile=profile,filters=filters.model_dump(mode='json'))
    service.store_jobs([index_job(),index_job('old',age=9),index_job('senior',title='Senior AI Engineer')],time.time())
    # Saved states must survive index seeding and queue delivery.
    run='previous';db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'complete',?)",(run,agent['id'],time.time()-5))
    job=index_job();db.execute('INSERT INTO matches VALUES(?,?,?,?,?,?)',(agent['id'],job['id'],run,80,db.encode({}),'saved'))
    published=[]
    async def publish(run_id):
        rows=db.query('SELECT job_id,status FROM matches WHERE agent_id=? AND run_id=?',(agent['id'],run_id))
        assert any(r['job_id']==job['id'] and r['status']=='saved' for r in rows)
        published.append(run_id)
    monkeypatch.setattr(runtime,'queued',lambda:True)
    monkeypatch.setattr(search_queue,'publish',publish)
    assert client.post('/api/search',json={},headers=HEADERS).status_code==200
    assert published
    jobs=client.get('/api/jobs').json()['jobs']
    assert any(j['id']==job['id'] for j in jobs)
    assert all(j['source_id']!='old' for j in jobs)


def test_detail_cache_lookup_does_not_query_per_job(monkeypatch):
    job=index_job();cache={job['id']:{'data':db.encode(job),'last_seen':time.time()}}
    def unexpected(*args):raise AssertionError('Per-job DB query regressed')
    monkeypatch.setattr(db,'query',unexpected)
    for _ in range(100):assert source_cache.details(copy.deepcopy(job),cache)


def test_confirmed_experience_suggests_one_to_three_and_preserves_explicit_range(client):
    account(client);client.post('/api/agent',json={'name':'Experience search'},headers=HEADERS)
    resume='Alex Example\nAI Engineer\nPython, RAG, FastAPI, AWS, SQL and LangGraph. Built LLM retrieval services and chatbots for document search. Professional experience: 2.2 years.'
    result=client.post('/api/agent/resume',data={'text':resume},headers=HEADERS)
    profile=result.json()['agent']['profile'];profile['experience_years']=2.2
    result=client.post('/api/agent/profile',json={'profile':profile},headers=HEADERS)
    assert result.status_code==200,result.text
    f=result.json()['agent']['filters']
    assert (f['experience_min'],f['experience_max'],f['compatible_only'])==(1,3,True)
    result=client.post('/api/agent/chat',json={'message':'Gen AI Engineer in India, last 24 hours, 1-3 years','use_ai':True},headers=HEADERS)
    assert result.status_code==200,result.text
    f=result.json()['agent']['filters']
    assert f['lookback_days']==1 and f['experience_min']==1 and f['experience_max']==3
    result=client.post('/api/agent/chat',json={'message':'Use 0-4 years instead','use_ai':False},headers=HEADERS)
    assert result.json()['agent']['filters']['experience_max']==4


def test_common_filter_change_needs_no_model_roundtrip(monkeypatch):
    from app import ai
    async def forbidden(*args,**kw):raise AssertionError('Common filter changes must stay local')
    monkeypatch.setattr(ai,'structured',forbidden)
    f=asyncio.run(ai.requirements('I want last 24 hours job postings with max experience of 1-3 years',{'experience_years':2.2},Filters().model_dump(mode='json')))
    assert (f.lookback_days,f.experience_min,f.experience_max)==(1,1,3)


def test_model_schema_echo_keywords_are_not_filter_values(monkeypatch):
    from app import ai
    import httpx
    monkeypatch.setenv('NVIDIA_API_KEY','fake-test-key')
    monkeypatch.setenv('NVIDIA_BASE_URL','https://model.example.test/v1')
    payload={'roles':['AI Engineer'],'experience_min':1,'experience_max':3,'additionalProperties':False,'properties':{'roles':{'type':'array'}},'required':['roles'],'type':'object'}
    class Response:
        status_code=200
        def json(self):return {'choices':[{'message':{'content':json.dumps(payload)}}]}
    class Client:
        def __init__(self,*a,**kw):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def post(self,*a,**kw):return Response()
    monkeypatch.setattr(ai.httpx,'AsyncClient',Client)
    f=asyncio.run(ai.structured('Extract filters',{},Filters))
    assert f.experience_min==1 and f.experience_max==3


def test_company_history_is_not_candidate_experience():
    from app.parsing import experience
    body="Accor Plus, Accor's leading loyalty subscription business for over 30 years, offers experiences to over 450,000 members.\nBuild RAG applications in Python."
    assert experience(body)['min'] is None
    assert experience(body+'\nRequired qualifications\nMinimum 2 years of professional experience in Python.')['min']==2


def test_turso_connections_reuse_http_but_not_transaction_state(monkeypatch):
    from app import turso
    clients=[]
    class Client:
        is_closed=False
        def __init__(self,**kw):clients.append(self)
        def close(self):self.is_closed=True
    monkeypatch.setattr(turso.httpx,'Client',Client)
    a=turso.Connection('libsql://example.turso.io','test-token',transactional=False)
    b=turso.Connection('libsql://example.turso.io','test-token',transactional=False)
    assert a.client is b.client and len(clients)==1
    a.baton='transaction-a'
    assert b.baton is None
    a.baton=None;a.close()
    assert not b.client.is_closed
    c=turso.Connection('libsql://example.turso.io','rotated-token',transactional=False)
    assert c.client is not b.client and b.client.is_closed


def test_schema_three_migration_preserves_existing_account_and_saved_job(client):
    account(client)
    uid=db.query('SELECT id FROM users')[0]['id']
    original=db.query('SELECT password FROM users')[0]['password']
    db.execute("UPDATE app_meta SET value='3' WHERE key='schema_version'")
    db.execute('DROP TABLE account_recovery');db.execute('DROP TABLE password_events')
    with pytest.raises(RuntimeError):db.check_schema()
    db.init(interrupt_runs=False);db.check_schema()
    assert db.query('SELECT password FROM users WHERE id=?',(uid,))[0]['password']==original
    assert db.query('SELECT COUNT(*) AS n FROM account_recovery')[0]['n']==0
    assert client.get('/api/session').json()['user']['recovery_configured']==0


@pytest.mark.parametrize('phrase',['Find gen ai jobs matching above profile','genai jobs','generative ai roles','LLM openings','AI jobs'])
def test_conversational_role_aliases_never_mean_all_roles(phrase):
    from app.parsing import basic_requirements
    f=basic_requirements(phrase,{'experience_years':2.2,'skills':['Python','RAG','LangGraph']},Filters(roles=[]).model_dump(mode='json'))
    assert f['roles'] and f['roles'][0] in ('GenAI Engineer','AI Engineer')
    assert (f['experience_min'],f['experience_max'],f['compatible_only'])==(1,3,True)


def test_exact_legacy_conversation_restores_context_and_excludes_brokerage(client,monkeypatch):
    account(client);client.post('/api/agent',json={'name':'Legacy search'},headers=HEADERS)
    uid=client.get('/api/session').json()['user']['id'];a=db.agent(uid)
    profile={'headline':'AI Engineer','skills':['Python','SQL','RAG','FastAPI','LangGraph'],'experience_years':2.2}
    db.update_agent(a['id'],a['revision'],stage='ready',profile=profile,resume_text='AI engineer in Gurugram, Delhi NCR. Built RAG applications, Python APIs and MCP agents.',filters=Filters(roles=[]).model_dump(mode='json'))
    first=client.post('/api/agent/chat',json={'message':'Find gen ai jobs matching above profile'},headers=HEADERS)
    assert first.status_code==200,first.text
    f=first.json()['agent']['filters']
    assert f['roles']==['GenAI Engineer'] and f['locations']==['India'] and f['resume_match']
    assert (f['experience_min'],f['experience_max'],f['compatible_only'])==(1,3,True)
    second=client.post('/api/agent/chat',json={'message':'i want last 24 hours job posting'},headers=HEADERS)
    assert second.status_code==200
    f=second.json()['agent']['filters']
    assert f['roles']==['GenAI Engineer'] and f['locations']==['India'] and f['lookback_days']==1
    assert 'last 1 day;' in second.json()['agent']['messages'][-1]['text']
    aligned=index_job();broker=index_job('broker','Brokerage Billing Agent');broker['description']='2-3 years experience in Accounting or Brokerage operations. Learn global logistics industry processes and SQL reports.'
    service.store_jobs([aligned,broker],time.time())
    started=[];monkeypatch.setattr(service,'launch',lambda a,r:started.append(r))
    result=client.post('/api/agent/chat',json={'message':'Yes, search'},headers=HEADERS)
    assert result.status_code==200,result.text
    data=client.get('/api/jobs').json()
    assert [j['id'] for j in data['jobs']]==[aligned['id']]
    db.execute("UPDATE runs SET status='complete' WHERE id=?",(started[0],))
    again=client.post('/api/agent/chat',json={'message':'Yes, search'},headers=HEADERS)
    assert again.status_code==200 and again.json().get('notice') and len(started)==1


def test_resume_matching_still_applies_when_role_array_is_empty():
    from app.matching import evaluate_job
    from app.alignment import candidate_profile
    f=Filters(roles=[],resume_match=True,compatible_only=True,experience_min=1,experience_max=3)
    profile=candidate_profile({'skills':['Python','SQL','RAG','LangGraph'],'experience_years':2.2})
    unrelated=index_job('broker','Brokerage Billing Agent');unrelated['description']='2 years professional experience in accounting and SQL reporting.'
    assert evaluate_job(unrelated,f,profile)[0] is None
    assert evaluate_job(index_job(),f,profile)[0] is not None


def test_two_to_three_plus_experience_preserves_lower_bound():
    from app.parsing import experience
    for text in ['2-3+ years of hands-on experience developing AI applications.','2\u20133+ years of professional experience with Python.']:
        e=experience(text)
        assert e['min']==2 and e['max'] is None


def test_profile_requires_confirmed_experience(client):
    account(client);client.post('/api/agent',json={'name':'Pending experience'},headers=HEADERS)
    resume='Alex Example\nAI Engineer, Gurugram\nBuild RAG services with Python, FastAPI and LangGraph. Work on MCP integrations and vector search systems.'
    res=client.post('/api/agent/resume',data={'text':resume},headers=HEADERS)
    assert client.post('/api/agent/profile',json={'profile':res.json()['agent']['profile']},headers=HEADERS).status_code==400
    assert client.post('/api/agent/chat',json={'message':'Yes'},headers=HEADERS).status_code==400



def test_zoho_public_list_filters_nonpublic_and_keeps_date_precision():
    from app import zoho
    from html import escape
    rows=[{'id':'779816000018057001','Posting_Title':'Gen AI engineer','Publish':True,'Opportunity_Type':'Active Job Opening','Country':'India','City':'Pune','Date_Opened':'2026-12-02','Job_Description':'Build RAG applications in Python. Minimum 2 years of professional experience.'},
          {'id':'779816000018057002','Posting_Title':'Private job','Publish':False,'Opportunity_Type':'Active Job Opening'}]
    html='<input id="jobs" value="'+escape(json.dumps(rows),quote=True)+'"><input id="meta" value="{}">'
    data,_=zoho.payload(html)
    first=zoho.job_record('zoho:execo',data[0]);assert first['date_precision']=='day' and first['country_code']=='IN' and not first['needs_details']
    assert zoho.job_record('zoho:execo',data[1]) is None
    data[0].pop('Date_Opened');assert zoho.job_record('zoho:execo',data[0])['published_at'] is None
    from app import enterprise
    assert enterprise.source_from_url('https://execo.zohorecruit.com/jobs/Careers')=='zoho:execo'
    assert enterprise.source_from_url('https://another-employer.zohorecruit.com/jobs/Careers')=='zoho:another-employer:com:Careers'


def test_zoho_embedded_job_detail_identity_and_closed_guard(monkeypatch):
    from app import zoho
    rows=[{'id':'779816000018057001','Posting_Title':'Gen AI engineer','Publish':True,'Opportunity_Type':'Active Job Opening','Country':'India','Date_Opened':'2026-12-02','Job_Description':'Build RAG applications in Python.'}]
    encoded=json.dumps(rows).replace('"',r'\x22')
    # Public Zoho detail pages escape JSON inside a JS string; no JS execution is needed.
    html="jobs=JSON.parse('"+encoded+"');"
    assert zoho.payload(html)[0][0]['id']==rows[0]['id']
    job=zoho.job_record('zoho:execo',rows[0]);job['source_id']='999999999999999999'
    async def page(*a,**kw):return html
    monkeypatch.setattr(zoho.portal_support,'page',page)
    with pytest.raises(ValueError):asyncio.run(zoho.detail(None,job))
    rows[0]['Opportunity_Type']='Filled';assert zoho.job_record('zoho:execo',rows[0]) is None


@pytest.mark.parametrize('title,body,minimum',[
    ('Platform Engineering Specialist (3-7 Yrs)','3-7 years of cloud-native development. Build RAG tools in Python.',3),
    ('Senior Platform Engineer (7-12 Yrs)','6-12 years of cloud-native development. Build RAG tools in Python.',7),
    ('AI Engineer (3\u20137 yrs)','Build RAG tools in Python.',3),
    ('AI Engineer (3\u20147 YOE)','Build RAG tools in Python.',3),
])
def test_title_and_cloud_native_years_are_mandatory(title,body,minimum):
    from app.parsing import job_experience
    from app.matching import evaluate_job
    job=index_job('specialist',title);job['description']=body
    assert job_experience(job)['min']==minimum
    profile={'skills':['Python','RAG','LangGraph'],'experience_years':2.2}
    f=Filters(roles=['GenAI Engineer'],resume_match=True,compatible_only=True,experience_min=1,experience_max=3)
    assert evaluate_job(job,f,profile)[0] is None


@pytest.mark.parametrize('title',['Principal Data Systems Software Engineer','Senior Application Engineer','Staff AI Engineer'])
def test_unverified_senior_scope_is_not_a_junior_match(title):
    from app.matching import evaluate_job
    job=index_job('senior',title);job['description']='Build RAG applications in Python and FastAPI. Design multi-agent workflows with LangGraph.'
    profile={'skills':['Python','RAG','LangGraph','FastAPI'],'experience_years':2.2}
    f=Filters(roles=['GenAI Engineer'],resume_match=True,compatible_only=True,experience_min=1,experience_max=3)
    assert evaluate_job(job,f,profile)[0] is None


def test_primary_specialist_stack_requires_resume_evidence():
    from app.alignment import assess,candidate_profile
    job=index_job('abap','Application Engineer - ABAP OO')
    profile={'skills':['Python','RAG','LangGraph','FastAPI'],'experience_years':2.2}
    f=Filters(roles=['GenAI Engineer'],resume_match=True)
    assert assess(job,f,candidate_profile(profile))[1]
    assert assess(job,f,candidate_profile({**profile,'skills':profile['skills']+['ABAP']}))[1] is None


def test_new_shared_index_jobs_appear_without_repeating_a_past_scan(client,monkeypatch):
    account(client);client.post('/api/agent',json={'name':'Dynamic results'},headers=HEADERS)
    uid=client.get('/api/session').json()['user']['id'];a=db.agent(uid)
    f=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=3,compatible_only=True,resume_match=True,experience_min=1,experience_max=3)
    db.update_agent(a['id'],a['revision'],stage='ready',profile={'skills':['Python','RAG','LangGraph','FastAPI'],'experience_years':2.2},filters=f.model_dump(mode='json'))
    rid=db.uid();db.execute("INSERT INTO runs(id,agent_id,status,started,summary) VALUES(?,?,'complete',?,'{}')",(rid,a['id'],time.time()))
    assert client.get('/api/jobs').json()['total']==0
    j=index_job('fresh');j['source']='ashby:new-board'
    monkeypatch.setattr(service,'selected_sources',lambda filters:['ashby:new-board'])
    service.store_jobs([j],time.time())
    data=client.get('/api/jobs').json()
    assert data['total']==1 and data['jobs'][0]['id']==j['id']
    assert client.patch('/api/jobs/'+j['id'],json={'status':'hidden'},headers=HEADERS).status_code==200
    assert client.get('/api/jobs').json()['total']==0
    a=db.agent(uid);f.locations=['United States'];db.update_agent(a['id'],a['revision'],filters=f.model_dump(mode='json'))
    assert client.get('/api/jobs').json()['total']==0


def test_genai_skill_leverage_allows_adjacent_stack_while_ranking_exact_higher():
    from app.matching import evaluate_job
    from app.parsing import basic_requirements
    profile={'experience_years':2.2,'skills':['Python','FastAPI','RAG','LangGraph','AWS']}
    filters=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=1,compatible_only=True,resume_match=True,experience_min=1,experience_max=3)
    exact=index_job('exact');exact['description']='Requirements: 1-3 years experience. Build RAG pipelines with Python, FastAPI and LangGraph.'
    adjacent=index_job('adj');adjacent['description']='Requirements: 1-3 years experience. Build production LLM and agentic workflows on AWS Bedrock using LlamaIndex.'
    wrong_domain=index_job('mkt','Marketing Manager');wrong_domain['description']='Requirements: 1-3 years experience. Build campaigns using AI coding assistants.'
    r_exact,_=evaluate_job(exact,filters,profile)
    r_adj,why_adj=evaluate_job(adjacent,filters,profile)
    assert r_exact and r_adj,why_adj
    assert r_adj[1]['alignment']['label']=='Aligned role (skill leverage)'
    assert r_exact[0]>r_adj[0]
    assert evaluate_job(wrong_domain,filters,profile)[0] is None
    broader=basic_requirements('broader skills last 24 hours',profile,filters.model_dump(mode='json'))
    assert broader['resume_match'] is False and broader['lookback_days']==1 and broader['roles']==['GenAI Engineer']


def test_schedule_boards_uses_indexed_country_query_and_tolerates_db_errors(monkeypatch):
    import sqlite3
    seen=[]
    def fake_query(sql,args=()):
        seen.append(sql)
        if 'FROM jobs' in sql:raise sqlite3.OperationalError('Transient DB timeout')
        return []
    monkeypatch.setattr(db,'query',fake_query)
    cached,live,deferred=service._schedule_boards(['greenhouse:anthropic','ashby:openai'],Filters(locations=['India']))
    assert not any('json_extract' in s for s in seen)
    assert len(live)==2 and deferred==[]
