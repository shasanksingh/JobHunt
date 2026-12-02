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
