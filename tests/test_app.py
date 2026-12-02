import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone,date
import json
import time
import pytest
from fastapi.testclient import TestClient
from app import db,sources,service,parsing
from app.main import app,ORIGIN
from app.models import Filters
from app.matching import filter_job

HEADERS={'Origin':ORIGIN}
RESUME='Alex Example\nAI Engineer\nPython, RAG, FastAPI, AWS, SQL and LangGraph.\nBuilt a retrieval application and supported Linux deployments.\nProfessional experience: 3 years.'


@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'test.sqlite'))
    monkeypatch.delenv('NVIDIA_API_KEY',raising=False)
    with TestClient(app,base_url=ORIGIN) as client:yield client


def register(client,email='alex@example.test'):
    response=client.post('/api/register',json={'email':email,'password':'A long example password 123!','password_confirm':'A long example password 123!','name':'Alex','recovery_question':'nickname','recovery_answer':'Silver comet'},headers=HEADERS)
    assert response.status_code==200,response.text
    return response


def onboard(client):
    register(client)
    assert client.post('/api/agent',json={'name':'AI search'},headers=HEADERS).status_code==200
    response=client.post('/api/agent/resume',data={'text':RESUME},headers=HEADERS)
    assert response.status_code==200,response.text
    profile=response.json()['agent']['profile'];profile['experience_years']=3
    assert client.post('/api/agent/profile',json={'profile':profile},headers=HEADERS).status_code==200
    response=client.post('/api/agent/chat',json={'message':'AI Engineer in India, last 3 days, 2-5 years, Python and AWS'},headers=HEADERS)
    assert response.status_code==200,response.text
    filters=response.json()['agent']['filters'];filters['sources']=['ashby:openai'];filters['source_scope']='selected';filters['discover_companies']=False
    assert client.post('/api/agent/filters',json={'filters':filters},headers=HEADERS).status_code==200
    return filters


def fixture_job(published=None):
    return sources.normalize('ashby:openai',{'id':'example-job','title':'AI Engineer','location':'Bengaluru, India','workplaceType':'Remote','descriptionPlain':'Requirements\nMinimum 3 years of professional experience with Python and AWS.\nBuild RAG services with FastAPI and SQL.','publishedAt':published or (datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat(),'jobUrl':'https://jobs.ashbyhq.com/openai/example-job','applyUrl':'https://jobs.ashbyhq.com/openai/example-job/application','isListed':True})


def test_accounts_hashes_and_private_routes(client):
    assert client.get('/api/agent').status_code==401
    result=register(client);assert result.cookies.get('jobhunt_session')
    stored=db.query('SELECT * FROM users')[0]
    assert 'A long example password' not in stored['password']
    cookie=result.headers['set-cookie'];assert 'HttpOnly' in cookie and 'SameSite=lax' in cookie
    assert client.get('/.env').status_code==404
    assert 'NVIDIA_API_KEY' not in client.get('/api/session').text
    assert client.post('/api/logout',json={},headers=HEADERS).status_code==200
    assert client.get('/api/agent').status_code==401
    assert client.post('/api/login',json={'email':'alex@example.test','password':'A long example password 123!'},headers=HEADERS).status_code==200


def test_single_agent_and_delete_before_recreate(client):
    register(client)
    assert client.post('/api/agent',json={'name':'First'},headers=HEADERS).status_code==200
    assert client.post('/api/agent',json={'name':'Second'},headers=HEADERS).status_code==409
    assert client.delete('/api/agent',headers=HEADERS).status_code==200
    assert client.post('/api/agent',json={'name':'Replacement'},headers=HEADERS).status_code==200


def test_duplicate_agent_race_cannot_bypass_unique_constraint(client):
    register(client)
    cookie=client.cookies.get('jobhunt_session')
    def create(name):
        return client.post('/api/agent',json={'name':name},headers={**HEADERS,'Cookie':'jobhunt_session='+cookie}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(create,['First search','Second search']))
    assert sorted(results)==[200,409]
    assert len(db.query('SELECT * FROM agents'))==1


def test_accounts_cannot_read_or_mutate_each_others_agent(client):
    onboard(client);owner_cookie=client.cookies.get('jobhunt_session');owner_id=client.get('/api/agent').json()['agent']['id']
    client.post('/api/logout',json={},headers=HEADERS);register(client,'other@example.test')
    assert client.get('/api/agent').json()['agent'] is None
    assert client.delete('/api/agent',headers=HEADERS).status_code==404
    assert db.query('SELECT id FROM agents WHERE id=?',(owner_id,))
    assert client.patch('/api/jobs/example',json={'status':'applied'},headers=HEADERS).status_code==404
    assert owner_cookie!=client.cookies.get('jobhunt_session')


def test_resume_first_then_requirements_and_filters(client):
    register(client);client.post('/api/agent',json={'name':'My search'},headers=HEADERS)
    assert client.post('/api/agent/chat',json={'message':'Find jobs'},headers=HEADERS).status_code==409
    assert client.post('/api/search',json={},headers=HEADERS).status_code==409
    response=client.post('/api/agent/resume',files={'file':('resume.txt',RESUME.encode(),'text/plain')},headers=HEADERS)
    assert response.status_code==200,response.text
    agent=response.json()['agent'];assert agent['stage']=='review' and 'resume_text' not in agent
    assert {'Python','AWS','RAG'}<=set(agent['profile']['skills'])
    assert agent['profile']['experience_years'] is None
    client.post('/api/agent/profile',json={'profile':agent['profile']},headers=HEADERS)
    assert client.post('/api/search',json={},headers=HEADERS).status_code==409


def test_csrf_and_input_boundaries(client):
    assert client.post('/api/register',json={'email':'alex@example.test','password':'A long example password'},headers={'Origin':'https://attacker.example'}).status_code==403
    assert client.post('/api/register',content='x'*80001,headers=HEADERS).status_code==413
    onboard(client)
    filters=client.get('/api/agent').json()['agent']['filters'];filters['experience_min']=10;filters['experience_max']=2
    assert client.post('/api/agent/filters',json={'filters':filters},headers=HEADERS).status_code==422
    filters['experience_min']=0;filters['sources']=['https://127.0.0.1/private']
    assert client.post('/api/agent/filters',json={'filters':filters},headers=HEADERS).status_code==400


def test_date_semantics_do_not_treat_updates_as_new():
    old=(datetime.now(timezone.utc)-timedelta(days=30)).isoformat()
    job=sources.normalize('greenhouse:example',{'id':7,'title':'AI Engineer','location':{'name':'India'},'first_published':old,'updated_at':datetime.now(timezone.utc).isoformat(),'content':'<p>Minimum 3 years of Python experience.</p>','absolute_url':'https://example.com/jobs/7'})
    filters=Filters(roles=['AI Engineer'],lookback_days=3)
    assert not filter_job(job,filters,{})[0]
    job['published_at']=None
    assert not filter_job(job,filters,{})[0]
    filters.include_unknown_date=True
    accepted,reasons=filter_job(job,filters,{})
    assert accepted and any('unknown' in reason for reason in reasons)


def test_custom_dates_are_inclusive_in_selected_local_offset():
    filters=Filters(roles=['AI Engineer'],date_mode='range',date_from=date(2026,11,25),date_to=date(2026,11,25),timezone_offset=-330)
    assert filter_job(fixture_job('2026-11-24T19:00:00+00:00'),filters,{})[0]
    assert not filter_job(fixture_job('2026-11-25T18:30:00+00:00'),filters,{})[0]


def test_experience_required_preferred_and_unknown():
    assert parsing.experience('Minimum 3-5 years of professional experience with Python.')['min']==3
    assert parsing.experience('Ideally 7 years of Python experience preferred.')['kind']=='preferred'
    assert parsing.experience('A 4 year degree is required. The company was founded 10 years ago.')['min'] is None
    job=fixture_job();filters=Filters(experience_min=2,experience_max=5,compatible_only=True)
    assert filter_job(job,filters,{'experience_years':3})[0]
    assert not filter_job(job,filters,{'experience_years':2})[0]


def test_remote_location_is_not_assumed_worldwide():
    job=fixture_job();job['location']='United States';job['workplace']='remote'
    filters=Filters(locations=['India'],workplace='remote')
    assert not filter_job(job,filters,{})[0]
    job['location']='Bangalore, India';assert filter_job(job,filters,{})[0]


def test_normalization_plaintext_and_url_validation():
    job=fixture_job();assert job['company']=='OpenAI' and job['workplace']=='remote'
    assert sources.clean_url('javascript:alert(1)')==''
    assert sources.plain('<p>Hello</p><script>bad()</script><p>World</p>')=='Hello\nWorld'
    assert sources.plain('&lt;p&gt;Python experience&lt;/p&gt;')=='Python experience'
    assert sources.clean_url('https://example.com/apply?id=5&utm_source=tracking')=='https://example.com/apply?id=5'
    with pytest.raises(ValueError):sources.validate_source('greenhouse:../private')


def test_search_persists_matches_and_agent_deletion_removes_history(client,monkeypatch):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id']);run_id=db.uid()
    async def fetch(*args):return [fixture_job()]
    monkeypatch.setattr(sources,'fetch_board',fetch)
    db.execute('INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,?,?)',(run_id,agent['id'],'running',time.time()))
    asyncio.run(service.search(agent,run_id))
    result=client.get('/api/jobs').json();assert result['total']==1 and result['latest_run']['status']=='complete'
    job=result['jobs'][0];assert job['reasons']['matched_skills'] and job['reasons']['evidence']
    assert client.patch('/api/jobs/'+job['id'],json={'status':'saved'},headers=HEADERS).status_code==200
    assert client.get('/api/jobs?status=saved').json()['total']==1
    client.delete('/api/agent',headers=HEADERS)
    assert not db.query('SELECT * FROM runs') and not db.query('SELECT * FROM matches')
    assert db.query('SELECT * FROM jobs')  # Public cache is separate from private history.


def test_all_source_failures_are_not_a_successful_empty_search(client,monkeypatch):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id']);run_id=db.uid()
    async def fail(*args):raise ValueError('Source unavailable')
    monkeypatch.setattr(sources,'fetch_board',fail)
    db.execute('INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,?,?)',(run_id,agent['id'],'running',time.time()))
    asyncio.run(service.search(agent,run_id))
    result=client.get('/api/jobs').json();assert result['latest_run']['status']=='failed';assert result['latest_run']['summary']['errors']

def test_gen_ai_title_alias_and_classic_all_roles():
    from app.matching import role_matches
    job=fixture_job();job['title']='Senior GenAI Engineer'
    assert role_matches(job,['Gen AI Engineer'])
    job['title']='Software Engineer';job['description']='Build generative AI services with large language models.'
    assert role_matches(job,['Gen AI Engineer'])
    job['description']='Develop accounting applications.'
    assert not role_matches(job,['Gen AI Engineer'])
    assert role_matches(job,[])


def test_classic_search_needs_no_resume_and_reuses_one_agent(client,monkeypatch):
    register(client);started=[]
    monkeypatch.setattr(service,'launch',lambda agent,run:started.append((agent,run)))
    filters=Filters(source_scope='selected',discover_companies=False,sources=['ashby:openai']).model_dump(mode='json')
    response=client.post('/api/classic/search',json={'filters':filters},headers=HEADERS)
    assert response.status_code==200,response.text
    agent=response.json()['agent'];assert agent['stage']=='resume'
    assert started and len(db.query('SELECT * FROM agents'))==1
    assert not db.agent(client.get('/api/session').json()['user']['id'])['resume_text']
    assert client.post('/api/agent',json={'name':'Duplicate'},headers=HEADERS).status_code==409
    db.execute("UPDATE runs SET status='complete'")
    assert client.post('/api/classic/search',json={'filters':filters},headers=HEADERS).status_code==200
    assert len(db.query('SELECT * FROM agents'))==1


def test_chat_profile_confirmation_proposal_then_automatic_search(client,monkeypatch):
    register(client);client.post('/api/agent',json={},headers=HEADERS)
    client.post('/api/agent/resume',data={'text':RESUME},headers=HEADERS)
    response=client.post('/api/agent/chat',json={'message':'2.1 years'},headers=HEADERS)
    assert response.status_code==200,response.text
    assert response.json()['agent']['profile']['experience_years']==2.1
    assert client.post('/api/agent/chat',json={'message':'yes'},headers=HEADERS).status_code==400
    response=client.post('/api/agent/chat',json={'message':'Gen AI Engineer in India, last 7 days, 1-3 years, all companies'},headers=HEADERS)
    assert response.status_code==200,response.text
    assert response.json()['agent']['messages'][-1]['kind']=='proposal'
    assert not db.query('SELECT * FROM runs')
    started=[];monkeypatch.setattr(service,'launch',lambda agent,run:started.append(run))
    response=client.post('/api/agent/chat',json={'message':'Yes, search'},headers=HEADERS)
    assert response.status_code==200,response.text
    assert started==[response.json()['run_id']]
    assert response.json()['agent']['stage']=='ready'


def test_no_provider_branding_in_ui_or_session(client):
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    assert 'nvidia' not in client.get('/api/session').text.lower()
    for name in ['index.html','app.js','style.css']:
        assert 'nvidia' not in (root/'static'/name).read_text(encoding='utf-8').lower()


def test_career_source_resolver_and_host_boundary():
    from app.enterprise import source_from_url
    assert source_from_url('https://adobe.wd5.myworkdayjobs.com/en-US/external_experienced/job/a')=='workday:adobe:wd5:external_experienced'
    assert source_from_url('https://jobs.ashbyhq.com/cohere/role')=='ashby:cohere'
    for url in ['https://evil.example/adobe.wd5.myworkdayjobs.com','http://jobs.ashbyhq.com/cohere','https://jobs.ashbyhq.com.evil.example/cohere','https://user:pass@jobs.ashbyhq.com/cohere']:
        assert source_from_url(url) is None
    sources.validate_source('career:hcltech');sources.validate_source('workday:adobe:wd5:external_experienced')
    with pytest.raises(ValueError):sources.validate_source('workday:localhost:wd5:../../')


def test_workday_listing_and_detail_normalization():
    from app import enterprise
    import httpx
    paths=[]
    def handler(request):
        paths.append(str(request.url))
        if request.method=='POST':return httpx.Response(200,json={'total':1,'jobPostings':[{'title':'GenAI Engineer','externalPath':'/job/India/Engineer_R1','locationsText':'India'}]})
        return httpx.Response(200,json={'jobPostingInfo':{'jobDescription':'<p>Minimum 2 years of Python experience.</p>','startDate':'2026-11-25','location':'India'}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            jobs=await enterprise.workday(client,'workday:adobe:wd5:external_experienced',Filters())
            assert len(jobs)==1 and jobs[0]['needs_details']
            job=await enterprise.workday_detail(client,jobs[0])
            assert not job['needs_details'] and job['experience']['min']==2 and job['published_at'].startswith('2026-11-25')
    asyncio.run(run());assert len(paths)==2


def test_hcl_microdata_and_pagination():
    from app import enterprise
    import httpx
    pages=[]
    def handler(request):
        if request.method=='POST':
            pages.append(json.loads(request.content)['pageNumber'])
            return httpx.Response(200,json={'totalJobs':26,'jobSearchResult':[{'response':{'id':str(pages[-1]*10+i),'unifiedStandardTitle':'AI Engineer','custprimecity':'Noida','custCountryRegion':['India'],'unifiedStandardStart':'11/25/26'}} for i in range(6 if pages[-1]==2 else 10)]})
        return httpx.Response(200,text='<span itemprop="description"><div>Build AI</div><p>Minimum 3 years of Python experience.</p></span><p>Footer</p>')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            jobs=await enterprise.hcl(client,'career:hcltech',Filters())
            assert pages==[0,1,2] and len(jobs)==26
            job=await enterprise.career_detail(client,jobs[0])
            assert not job['needs_details'] and job['experience']['min']==3
            assert 'Footer' not in job['description']
    asyncio.run(run())


def test_rejection_reasons_and_real_activity_are_reported(client,monkeypatch):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id']);run=db.uid()
    async def fetch(*args):return [fixture_job((datetime.now(timezone.utc)-timedelta(days=30)).isoformat())]
    monkeypatch.setattr(sources,'fetch_board',fetch)
    db.execute('INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,?,?)',(run,agent['id'],'running',time.time()))
    asyncio.run(service.search(agent,run))
    result=client.get('/api/jobs').json()['latest_run']['summary']
    assert result['excluded']['Publication date is outside your selected window.']==1
    assert result['activity'] and result['fetched']==1 and result['matched']==0

def test_public_catalog_contains_no_private_profile_data(client):
    job=fixture_job()
    db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?)',(job['id'],job['source'],job['source_id'],db.encode(job),time.time(),time.time()))
    response=client.get('/api/catalog')
    assert response.status_code==200
    data=response.json();assert data['total']==1 and data['companies']==1 and data['cached']
    assert data['jobs'][0]['title']==job['title']
    assert not {'profile','resume_text','messages','email','user_id','reasons'}&data['jobs'][0].keys()
    assert client.get('/api/catalog?page=0').status_code==400


def test_save_public_listing_without_search_is_private_and_not_a_search_run(client):
    job=fixture_job()
    db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?)',(job['id'],job['source'],job['source_id'],db.encode(job),time.time(),time.time()))
    register(client);client.post('/api/agent',json={},headers=HEADERS)
    response=client.patch('/api/jobs/'+job['id'],json={'status':'saved'},headers=HEADERS)
    assert response.status_code==200,response.text
    result=client.get('/api/jobs?status=saved').json()
    assert result['total']==1 and result['latest_run'] is None
    assert client.get('/api/catalog').json()['jobs'][0]['status']=='saved'
    client.post('/api/logout',json={},headers=HEADERS)
    assert client.get('/api/catalog').json()['jobs'][0]['status']=='new'
    register(client,'second-reader@example.test')
    assert client.get('/api/catalog').json()['jobs'][0]['status']=='new'
    assert len(db.query('SELECT * FROM matches'))==1

def test_genai_responsibilities_beyond_opening_paragraph_and_location():
    from app.matching import role_evidence
    job=fixture_job();job['title']='Software Engineer III';job['description']='Company overview. '*180+'\nResponsibilities: Build and deploy RAG pipelines with LangGraph and large language models.';job['location']='Surat, Gujarat'
    filters=Filters(roles=['Gen AI Engineer'],locations=['India'])
    assert filter_job(job,filters,{})[0]
    assert role_evidence(job,filters.roles)['type']=='responsibilities'
    job['title']='Marketing Manager';assert not filter_job(job,filters,{})[0]


def test_company_alias_exclusion_and_expired_jobs():
    job=fixture_job();job['company']='TCS'
    assert not filter_job(job,Filters(excluded_companies=['Tata Consultancy Services']),{})[0]
    job['company']='Example';job['valid_through']=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
    assert not filter_job(job,Filters(),{})[0]


def test_source_cache_reuses_full_board_across_filter_changes(client,monkeypatch):
    from app import source_cache
    import httpx
    calls=[]
    async def fetch(*args):calls.append(args[1]);return [fixture_job()]
    monkeypatch.setattr(sources,'fetch_board',fetch)
    async def run():
        async with httpx.AsyncClient() as c:
            first=await source_cache.fetch(c,'ashby:openai',Filters())
            second=await source_cache.fetch(c,'ashby:openai',Filters(roles=['Backend Engineer']))
            assert not first.cached and second.cached and len(second)==1
    asyncio.run(run());assert calls==['ashby:openai']


def test_source_backoff_respects_rate_limit(client,monkeypatch):
    from app import source_cache
    import httpx
    calls=[]
    async def fetch(*args):
        calls.append(1)
        response=httpx.Response(429,request=httpx.Request('GET','https://example.test'),headers={'Retry-After':'600'})
        raise httpx.HTTPStatusError('Rate limited',request=response.request,response=response)
    monkeypatch.setattr(sources,'fetch_board',fetch)
    async def run():
        async with httpx.AsyncClient() as c:
            with pytest.raises(httpx.HTTPStatusError):await source_cache.fetch(c,'ashby:openai',Filters())
            with pytest.raises(ValueError,match='Waiting'):await source_cache.fetch(c,'ashby:openai',Filters())
    asyncio.run(run());assert len(calls)==1


def test_partial_results_visible_before_slowest_source_finishes(client,monkeypatch):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id'])
    agent['filters']['sources']=['ashby:openai','ashby:cohere'];run=db.uid()
    db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'running',?)",(run,agent['id'],time.time()))
    async def work():
        release=asyncio.Event()
        async def fetch(c,key,*args):
            if key=='ashby:cohere':await release.wait();return []
            return [fixture_job()]
        monkeypatch.setattr(sources,'fetch_board',fetch)
        task=asyncio.create_task(service.search(agent,run))
        for _ in range(100):
            await asyncio.sleep(.01)
            if db.query('SELECT * FROM matches WHERE run_id=?',(run,)):break
        assert db.query('SELECT * FROM matches WHERE run_id=?',(run,))
        result=client.get('/api/jobs').json();assert result['total']==1 and result['latest_run']['status']=='running'
        release.set();await task
    asyncio.run(work())


def test_smartrecruiters_details_and_source_backed_dates():
    from app import public_sources
    import httpx
    offsets=[]
    def handler(request):
        if '/postings/' not in request.url.path:
            offset=int(request.url.params.get('offset','0'));offsets.append(offset)
            return httpx.Response(200,json={'totalFound':2,'content':[{'id':str(offset+1),'name':'Software Engineer AI','releasedDate':'2026-11-26T08:00:00Z','location':{'city':'Pune','country':'in','fullLocation':'Pune, India'},'company':{'name':'Example'},'visibility':'PUBLIC'}]})
        return httpx.Response(200,json={'jobAd':{'sections':{'jobDescription':{'text':'<p>Build GenAI services with Python. Minimum 2 years of experience.</p>'}}},'postingUrl':'https://jobs.smartrecruiters.com/Example/1','releasedDate':'2026-11-26T08:00:00Z'})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            rows=await public_sources.smartrecruiters(c,'smartrecruiters:Example',Filters(locations=['India']))
            assert offsets==[0,1] and len(rows)==2 and rows[0]['country_code']=='IN'
            job=await public_sources.smart_detail(c,rows[0]);assert not job['needs_details'] and job['experience']['min']==2
            assert job['published_at'].startswith('2026-11-26')
    asyncio.run(run())


def test_successfactors_uses_original_microdata_publication():
    from app import public_sources
    import httpx
    html='<span itemprop="description"><p>Build LLM services. Minimum 2 years of Python experience.</p></span><meta itemprop="datePosted" content="Wed Nov 25 00:00:00 UTC 2026"><meta itemprop="addressLocality" content="Trivandrum"><meta itemprop="addressCountry" content="IN">'
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text=html))) as c:
            job=public_sources.enterprise.generic_job('successfactors:ey','EY','1','AI Engineer','','','https://careers.ey.com/ey/job/1',needs_details=True)
            job=await public_sources.career_detail(c,job)
            assert job['published_at'].startswith('2026-11-25') and job['country_code']=='IN'
            assert 'Trivandrum' in job['location'] and not job['needs_details']
    asyncio.run(run())

def test_preferred_framework_does_not_relax_required_experience():
    exp=parsing.experience('4+ years of experience in Python application development (FastAPI Preferred)')
    assert exp['min']==4 and exp['kind']=='stated'
    job=fixture_job();job['experience']=exp
    assert not filter_job(job,Filters(compatible_only=True),{'experience_years':2.1})[0]


def test_related_roles_remain_subject_to_hard_filters_and_are_labelled(client,monkeypatch):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id'])
    agent['filters']['roles']=['GenAI Engineer'];agent['filters']['include_related']=True
    agent['profile']['skills']=['Python','PyTorch','Machine Learning'];agent['resume_text']='Python and PyTorch engineer developing machine learning models.'
    db.execute('UPDATE agents SET profile=?,resume_text=? WHERE id=?',(db.encode(agent['profile']),agent['resume_text'],agent['id']))
    okay=fixture_job();okay['title']='Machine Learning Engineer';okay['description']='Develop machine learning models using Python and PyTorch. Minimum 3 years of professional experience.';okay['experience']=parsing.experience(okay['description'])
    bad={**okay,'id':'other-job','source_id':'other-job','apply_url':okay['apply_url']+'-other','experience':{'min':6,'max':None,'kind':'required','evidence':'Minimum 6 years of experience.'}}
    # Re-extraction uses the original evidence, so the actual description must support the changed minimum.
    bad['description']='Develop machine learning models with Python and PyTorch. Minimum 6 years of professional experience.'
    agent['filters']['compatible_only']=True
    db.execute('UPDATE agents SET filters=? WHERE id=?',(db.encode(agent['filters']),agent['id']))
    async def fetch(*args):return [okay,bad]
    monkeypatch.setattr(sources,'fetch_board',fetch)
    run=db.uid();db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'running',?)",(run,agent['id'],time.time()))
    asyncio.run(service.search(agent,run))
    data=client.get('/api/jobs').json();assert data['total']==1 and data['match_counts']=={'exact':0,'related':1}
    assert data['jobs'][0]['reasons']['match_group']=='related'
    assert client.get('/api/jobs?group=exact').json()['total']==0
    assert client.get('/api/jobs?group=related').json()['total']==1


def test_ai_quality_security_are_related_not_direct_genai():
    from app.matching import role_evidence,related_role_evidence
    job=fixture_job();job['description']='Design and implement tests for agentic AI systems, RAG retrieval and large language models.'
    for title in ['QA Engineer 3','Information Security Engineer']:
        job['title']=title
        assert role_evidence(job,['Gen AI Engineer']) is None
        assert related_role_evidence(job,['Gen AI Engineer'])['type']=='related AI quality/security'
    job['title']='Software Engineer';assert role_evidence(job,['Gen AI Engineer'])


def test_cached_rejections_count_each_job_once(client,monkeypatch):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id']);run=db.uid()
    job=fixture_job((datetime.now(timezone.utc)-timedelta(days=30)).isoformat())
    service.store_jobs([job],time.time())
    async def fetch(*args):return [job]
    monkeypatch.setattr(sources,'fetch_board',fetch)
    db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'running',?)",(run,agent['id'],time.time()))
    asyncio.run(service.search(agent,run))
    summary=json.loads(db.query('SELECT summary FROM runs WHERE id=?',(run,))[0]['summary'])
    assert summary['excluded']['Publication date is outside your selected window.']==1


def test_account_settings_are_owned_validated_and_persistent(client):
    assert client.patch('/api/account',json={'name':'Changed'},headers=HEADERS).status_code==401
    register(client)
    assert client.patch('/api/account',json={'name':' '},headers=HEADERS).status_code==422
    assert client.patch('/api/account',json={'name':'Changed','email':'other@example.test'},headers=HEADERS).status_code==422
    response=client.patch('/api/account',json={'name':'Alex Updated'},headers=HEADERS)
    assert response.status_code==200 and response.json()['user']['name']=='Alex Updated'
    assert client.get('/api/session').json()['user']['name']=='Alex Updated'
    assert db.query('SELECT email FROM users')[0]['email']=='alex@example.test'
    client.post('/api/logout',json={},headers=HEADERS)
    assert client.patch('/api/account',json={'name':'Changed'},headers=HEADERS).status_code==401


def test_oracle_search_recovers_precise_date_and_full_requirements():
    from app import large_employers
    import httpx
    offsets=[]
    def handler(request):
        finder=request.url.params['finder']
        if request.url.path.endswith('recruitingCEJobRequisitionDetails'):
            assert 'Id=2' in finder
            return httpx.Response(200,json={'items':[{'Id':'2','ExternalDescriptionStr':'<p>Build RAG services using Python.</p>','ExternalQualificationsStr':'Minimum 2 years of professional experience.','ExternalPostedStartDate':'2026-11-26T19:15:00Z','PrimaryLocation':'Bengaluru, India','PrimaryLocationCountry':'IN'}]})
        assert 'location=India' in finder and 'POSTING_DATES_DESC' in finder
        offset=int(__import__('re').search(r'offset=(\d+)',finder)[1]);offsets.append(offset)
        return httpx.Response(200,json={'items':[{'TotalJobsCount':2,'requisitionList':[{'Id':str(offset+1),'Title':'AI Engineer','PrimaryLocation':'Bengaluru, India','PrimaryLocationCountry':'IN','PostedDate':'2026-11-26'}]}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            jobs=await large_employers.oracle(c,'oracle:jpmc',Filters(locations=['India']))
            assert offsets==[0,1]*4 and len(jobs)==2
            assert jobs[1]['published_at'] is None and jobs[1]['listed_date']=='2026-11-26'
            job=await large_employers.oracle_detail(c,jobs[1])
            assert job['published_at'].startswith('2026-11-26T19:15') and not job['needs_details']
            assert job['experience']['min']==2 and 'RAG' in job['description']
    asyncio.run(run())
    with pytest.raises(ValueError):sources.validate_source('oracle:untrusted-host')


def test_amazon_uses_country_filter_original_posting_and_qualification_text():
    from app import large_employers
    import httpx
    def handler(request):
        assert request.url.params['country']=='IND' and request.url.params['sort']=='recent'
        return httpx.Response(200,json={'hits':1,'jobs':[{'id':'1','id_icims':'123','title':'GenAI Engineer','location':'Bengaluru, India','country_code':'IND','job_path':'/en/jobs/123/genai-engineer','posted_date':'November 26, 2026','updated_time':'1 minute','description':'Build RAG services.','basic_qualifications':'Minimum 2 years of professional experience with Python.','preferred_qualifications':'Experience with AWS preferred.'}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            jobs=await large_employers.amazon(c,'amazon:jobs',Filters(locations=['India']))
            assert len(jobs)==1 and jobs[0]['experience']['min']==2
            assert jobs[0]['published_at'].startswith('2026-11-26') and jobs[0]['date_precision']=='day'
            assert jobs[0]['country_code']=='IN' and jobs[0]['apply_url']=='https://www.amazon.jobs/en/jobs/123/genai-engineer'
    asyncio.run(run())


def test_employer_registry_is_valid_and_has_no_case_duplicates():
    keys=[k.casefold() for k,n in sources.BOARDS]
    assert len(keys)==len(set(keys)) and len(keys)>100
    for key,name in sources.BOARDS:assert sources.validate_source(key) and name
    assert {'oracle:jpmc','oracle:oracle','oracle:amex','amazon:jobs','workday:pwc:wd3:Global_Experienced_Careers'}<=set(k for k,n in sources.BOARDS)


def test_employer_requests_are_private_and_admin_only(client,monkeypatch):
    first=register(client);user_id=first.json()['user']['id']
    assert client.get('/api/admin/employer-requests').status_code==403
    assert client.get('/api/admin/employer-request-count').status_code==403
    assert client.post('/api/employer-requests',json={'company':'Example Company','url':'https://localhost/careers'},headers=HEADERS).status_code==422
    assert client.post('/api/employer-requests',json={'company':'Example Company','url':'https://127.0.0.1/jobs'},headers=HEADERS).status_code==422
    data={'company':'Example Company','url':'https://jobs.ashbyhq.com/example-company','notes':'Engineering roles'}
    response=client.post('/api/employer-requests',json=data,headers=HEADERS);assert response.status_code==200
    identity=response.json()['id']
    assert client.post('/api/employer-requests',json=data,headers=HEADERS).status_code==409
    assert len(client.get('/api/employer-requests').json()['requests'])==1
    assert client.post('/api/admin/employer-requests/'+identity+'/review',json={'action':'approve'},headers=HEADERS).status_code==403
    client.post('/api/logout',json={},headers=HEADERS);register(client,'second-person@example.test')
    assert client.get('/api/employer-requests').json()['requests']==[]
    db.execute("INSERT INTO user_roles VALUES(?,'admin')",(client.get('/api/session').json()['user']['id'],))
    assert client.get('/api/session').json()['user']['is_admin']
    assert len(client.get('/api/admin/employer-requests').json()['requests'])==1
    assert client.get('/api/admin/employer-request-count').json()['pending']==1
    async def fetch(*args):return [fixture_job()]
    monkeypatch.setattr(sources,'fetch_board',fetch)
    result=client.post('/api/admin/employer-requests/'+identity+'/review',json={'action':'approve','note':'Official career feed verified.'},headers=HEADERS)
    assert result.status_code==200,result.text
    assert ('ashby:example-company','Example Company') in sources.connected_boards()
    assert db.query('SELECT status FROM employer_submissions')[0]['status']=='approved'
    assert client.post('/api/admin/employer-requests/'+identity+'/review',json={'action':'reject'},headers=HEADERS).status_code==409
    assert client.get('/api/admin/employers').status_code==200


def test_unknown_employer_link_is_saved_without_network_and_not_auto_approved(client,monkeypatch):
    register(client);person=client.get('/api/session').json()['user'];db.execute("INSERT INTO user_roles VALUES(?,'admin')",(person['id'],))
    calls=[]
    async def fetch(*args):calls.append(1);raise AssertionError('Must not fetch unrecognized URLs')
    monkeypatch.setattr(sources,'fetch_board',fetch)
    result=client.post('/api/employer-requests',json={'company':'A new startup','url':'https://example.com/jobs'},headers=HEADERS);identity=result.json()['id']
    result=client.post('/api/admin/employer-requests/'+identity+'/review',json={'action':'approve'},headers=HEADERS)
    assert result.status_code==422 and not calls
    assert db.query('SELECT status FROM employer_submissions')[0]['status']=='pending'
    result=client.post('/api/admin/employer-requests/'+identity+'/review',json={'action':'reject','note':'Please share the official supported career feed.'},headers=HEADERS)
    assert result.status_code==200
    assert client.get('/api/employer-requests').json()['requests'][0]['admin_note'].startswith('Please share')


def test_keka_publication_and_structured_experience_are_not_elapsed_label():
    from app import additional_sources,enterprise
    import httpx
    identifier='3054c8cd-dddf-410f-a6e4-6f479326a282'
    def handler(request):
        if '/api/' not in request.url.path:return httpx.Response(200,text='/ats/documents/'+identifier+'/careerportal/page.html')
        return httpx.Response(200,json=[{'id':123,'title':'Python AI Engineer','description':'Location: Surat, India\nDevelop RAG pipelines with Python.','jobLocations':[],'experience':'1.5 to 3','publishedOn':'2026-11-05T08:58:04.207Z','publishedSinceDays':0}])
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            jobs=await additional_sources.keka(c,'keka:example',Filters())
            assert jobs[0]['published_at'].startswith('2026-11-05') and jobs[0]['experience']['min']==1.5
            assert jobs[0]['location']=='Surat, India'
    asyncio.run(run())
    assert enterprise.source_from_url('https://employer.keka.com/careers/jobdetails/123')=='keka:employer'
    assert enterprise.source_from_url('https://www.keka.com/') is None


def test_bofa_public_search_uses_country_mode_and_original_date():
    from app import additional_sources
    import httpx
    def handler(request):
        assert request.url.params['search']=='jobsByCountry'
        return httpx.Response(200,json={'totalMatches':1,'jobsList':[{'jobRequisitionId':'123','postingTitle':'Manager','country':'India','primaryLocation':'Gurugram, India','jcrURL':'/en-us/job-detail/123/manager-india','postedDate':'11/25/2026','indexedDate':'11/27/2026'}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            jobs=await additional_sources.bofa(c,'bofa:careers',Filters(locations=['India']))
            assert len(jobs)==1 and jobs[0]['published_at'].startswith('2026-11-25')
    asyncio.run(run())


def test_compatibility_accepts_one_to_three_year_roles():
    job=fixture_job();job['experience']={'min':1,'max':3,'kind':'stated','evidence':'1-3 years of experience.'}
    assert filter_job(job,Filters(experience_min=0,experience_max=2.1,compatible_only=True),{'experience_years':2.1})[0]
    job['experience']['min']=3
    assert not filter_job(job,Filters(experience_min=0,experience_max=2.1,compatible_only=True),{'experience_years':2.1})[0]


def test_every_directory_employer_has_an_explicit_health_record(client):
    expected=json.loads((db.ROOT/'data/employers.json').read_text(encoding='utf-8'))['employers']
    rows=db.query('SELECT slug,status FROM employer_directory');lookup={r['slug']:r['status'] for r in rows}
    assert all(r['slug'] in lookup for r in expected)
    assert 'needs_verification' in lookup.values()


def test_generic_bank_title_requires_technical_ai_evidence_for_related_role():
    from app.matching import related_role_evidence
    job=fixture_job();job['title']='Manager';job['description']='Develop machine learning models using Python and SQL for quantitative risk analysis.'
    assert related_role_evidence(job,['GenAI Engineer'])
    job['description']='Manage customer service teams, relationship management and branch operations.'
    assert related_role_evidence(job,['GenAI Engineer']) is None


def broad_fixture(posted='2026-11-26T18:00:00Z'):
    known=lambda value:{'state':'known','value':value}
    return {'job_id':'public-job','currentness':'current','stale':False,'employer_name':known('A diverse startup'),'title':known('GenAI Engineer'),'description':known('Develop RAG services with Python. Minimum 2 years of professional experience.'),'locations':[known({'city':'Pune','country':'IN'})],'job_first_seen_at':'2026-11-27T19:00:00Z','postings':[{'posting_status':'listed','posting_url':known('https://jobs.ashbyhq.com/example/123'),'source_posted_at':posted,'source':'ashby'}]}


def test_broad_index_requires_current_full_records_and_original_source_date():
    from app import broad_jobs
    row=broad_fixture();job=broad_jobs.normalize(row)
    assert job['company']=='A diverse startup' and job['experience']['min']==2 and job['country_code']=='IN'
    assert job['published_at'].startswith('2026-11-26') and job['source']=='headcount:public'
    row['postings'][0]['source_posted_at']=None
    assert broad_jobs.normalize(row)['published_at'] is None
    row['description_truncated']=True;assert broad_jobs.normalize(row) is None
    row['description_truncated']=False;row['stale']=True;assert broad_jobs.normalize(row) is None


def test_broad_index_pages_and_keeps_partial_success_without_profile_submission(monkeypatch):
    from app import broad_jobs
    calls=[]
    async def call(client,name,args):
        calls.append(args)
        if len(calls)>1:raise ValueError('Page temporarily unavailable')
        return {'data':[broad_fixture()],'next_cursor':'cursor-to-page-2'}
    monkeypatch.setattr(broad_jobs,'public_call',call);monkeypatch.delenv('HEADCOUNTLABS_API_KEY',raising=False)
    filters=Filters(roles=['Gen AI Engineer'],locations=['India'],compatible_only=True,experience_max=2.1)
    jobs=asyncio.run(broad_jobs.search(None,'headcount:public',filters))
    assert len(jobs)==1 and jobs.notices
    assert calls[0]['filters']['country']=='IN' and calls[1]['cursor']=='cursor-to-page-2'
    assert not {'profile','resume','skills','experience_years'}&calls[0]['filters'].keys()


def test_broad_index_cache_accounts_for_dates_company_and_workplace():
    from app import source_cache
    a=Filters();b=a.model_copy(deep=True);b.lookback_days=1
    assert source_cache.key_for('headcount:public',a)!=source_cache.key_for('headcount:public',b)
    b=a.model_copy(deep=True);b.companies=['A startup']
    assert source_cache.key_for('headcount:public',a)!=source_cache.key_for('headcount:public',b)


def test_broad_index_keeps_required_attribution():
    from app import broad_jobs
    row=broad_fixture();row['postings'][0]['attribution']={'required':True,'text':'Employer data attribution','link':'https://example.com/source'}
    assert broad_jobs.normalize(row)['required_attribution']['text']=='Employer data attribution'
    row['postings'][0]['attribution']['link']='javascript:alert(1)'
    assert broad_jobs.normalize(row) is None


def test_job_views_retain_prior_matches_and_keep_company_decks_whole(client):
    onboard(client);agent=db.agent(client.get('/api/session').json()['user']['id'])
    older,newer=db.uid(),db.uid()
    for run,stamp in [(older,1),(newer,2)]:db.execute("INSERT INTO runs(id,agent_id,status,started,summary) VALUES(?,?,'complete',?,?)",(run,agent['id'],stamp,db.encode({'elapsed_seconds':8,'sources':[{'seconds':3}]})))
    rows=[]
    for n in range(29):
        job=fixture_job();job.update(id='deck-'+str(n),source_id='deck-'+str(n),company='Earlier Employer' if n<28 else 'Newest Employer')
        rows.append(job)
        service.store_jobs([job],time.time())
        db.execute('INSERT INTO matches VALUES(?,?,?,?,?,?)',(agent['id'],job['id'],older if n<28 else newer,80,db.encode({'match_group':'exact'}),'saved' if n==0 else 'new'))
    data=client.get('/api/jobs').json()
    assert data['total']==29 and data['companies']==2 and data['total_pages']==1
    assert len(data['jobs'])==29 and sum(j['discovery_state']=='retained' for j in data['jobs'])==28
    assert 'elapsed_seconds' not in json.dumps(data) and 'seconds' not in json.dumps(data['latest_run'])
    assert client.get('/api/jobs?status=saved').json()['total']==1
    job=rows[0];job['published_at']=(datetime.now(timezone.utc)-timedelta(days=20)).isoformat();service.store_jobs([job],time.time())
    assert client.get('/api/jobs').json()['total']==28
    history=client.get('/api/jobs?scope=earlier').json()
    assert history['total']==1 and history['jobs'][0]['id']==job['id']
    assert 'outside' in history['jobs'][0]['current_filter_note']
    assert client.get('/api/jobs?status=saved').json()['total']==1


def test_resume_relevance_rejects_incidental_ai_and_excess_domain_tenure():
    from app.matching import evaluate_job
    job=fixture_job();filters=Filters(roles=['GenAI Engineer'],compatible_only=True)
    profile={'experience_years':2.1,'skills':['Python','RAG','LLM']}
    job['title']='CX Sales Cloud Senior Principal Consultant'
    job['description']='Lead Sales Cloud projects. Python reporting skills. Awareness of Agentic AI and its applications in sales productivity.'
    assert evaluate_job(job,filters,profile)[0] is None
    job['title']='Senior Technical Lead';job['description']='Build RAG services with Python and LLMs.\nRequired Qualifications\n10+ years in Data Engineering or Platform Engineering.'
    assert parsing.experience(job['description'])['min']==10
    assert evaluate_job(job,filters,profile)[0] is None
    job['title']='Software Engineer';job['description']='Develop RAG services with Python and LLMs. Minimum 1-3 years of experience.'
    assert evaluate_job(job,filters,profile)[0]
    job['description']='Develop LLM services using Rust. Minimum 1-3 years of experience.'
    assert evaluate_job(job,filters,{'experience_years':2.1,'skills':['Python','SQL']})[0] is None
    assert parsing.experience('A 4 year degree is required. Founded 30 years ago.')['min'] is None
    assert parsing.experience('1 to 10 years of industry experience.\nRequired qualifications: 4 years of software engineering or related experience.')['min']==4


def test_duration_cleanup_is_recursive():
    assert db.strip_execution_metrics({'elapsed_seconds':3,'matched':2,'activity':[{'time':15,'text':'Ready'}],'sources':[{'seconds':8,'source':'example'}]})=={'matched':2,'activity':[{'text':'Ready'}],'sources':[{'source':'example'}]}


def test_preferred_section_does_not_become_required_tenure():
    value=parsing.experience('Basic Qualifications\n2+ years of Python software development experience.\nPreferred Qualifications\n5+ years of machine learning experience.')
    assert value['min']==2 and value['kind']!='preferred'


def test_counters_are_global_across_saved_and_company_views(client):
    onboard(client);a=db.agent(client.get('/api/session').json()['user']['id']);run=db.uid()
    db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'complete',?)",(run,a['id'],time.time()))
    for n,name in enumerate(['Oracle','Amazon']):
        j=fixture_job();j.update(id='counter-'+str(n),source_id='counter-'+str(n),company=name)
        service.store_jobs([j],time.time());db.execute('INSERT INTO matches VALUES(?,?,?,?,?,?)',(a['id'],j['id'],run,80,db.encode({}),'saved' if n==0 else 'new'))
    data=client.get('/api/jobs?status=saved').json()
    assert data['total']==1 and data['scope_counts']=={'current':2,'earlier':0} and data['saved_count']==1
    assert data['result_schema']==3
    assert client.get('/api/jobs?company=Amazon').json()['total']==1
    assert client.get('/api/jobs?company=Other').json()['scope_counts']['current']==2


def test_public_pheno_rippling_metadata_preserves_original_dates():
    from app import targeted_employers as t
    raw={'jobId':'P-236518','title':'Data Scientist','location':'Mumbai, India','description':'Build machine learning models with Python. Minimum 2 years of experience.','postedDate':'2026-11-26T00:00:00.000+0000','jobUpdatedDate':'2026-11-27T10:00:00Z'}
    html='phApp.ddo = '+json.dumps({'jobDetail':{'data':{'job':raw}}})+';'
    j=t.phenom_job(t.phenom_data(html)['jobDetail']['data']['job']);assert j['published_at'].startswith('2026-11-26') and j['experience']['min']==2
    data={'props':{'pageProps':{'apiData':{'jobPost':{'uuid':'b9c9dcb4-7528-4ed3-a057-854fbfa15d6a','name':'AI Voice Engineer','description':{'role':'Build LLM voice agents using Python.'},'createdOn':'2026-11-25T07:38:11-08:00'},'workLocations':['Gurugram, India']}}}}
    j=t.rippling_job('<script id="__NEXT_DATA__" type="application/json">'+json.dumps(data)+'</script>')
    assert j['published_at'] is None and j['record_created_at'] and j['company']=='Birdeye'
    for key in t.BASE:sources.validate_source(key)
    with pytest.raises(ValueError):sources.validate_source('phenom:untrusted')


def test_azure_openai_engineering_is_relevant_without_llm_acronym():
    from app.matching import evaluate_job
    j=fixture_job();j.update(title='Data Science / Python / Consultant Specialist',description='Integrate with Azure OpenAI through the approved platform. Build Python APIs for document processing. Minimum 2 years of experience.')
    assert evaluate_job(j,Filters(roles=['GenAI Engineer'],compatible_only=True),{'experience_years':2.1,'skills':['Python','RAG']})[0]


def test_source_backoff_applies_across_changed_query_keys(client):
    from app import source_cache
    db.execute("INSERT INTO source_snapshots VALUES(?,?,0,0,NULL,?,?)",('old-query-key','amazon:jobs','Employer returned HTTP 429.',time.time()+300))
    import httpx
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:pytest.fail('Backoff must prevent requests'))) as c:
            with pytest.raises(ValueError,match='Waiting'):await source_cache.fetch(c,'amazon:jobs',Filters())
    asyncio.run(run())


def test_unknown_years_do_not_make_director_or_expert_roles_junior_matches():
    from app.matching import evaluate_job
    job=fixture_job();job['description']='Build LLM applications with Python and RAG.'
    f=Filters(roles=['GenAI Engineer'],compatible_only=True);profile={'experience_years':2.1,'skills':['Python','RAG']}
    for title in ['Lead Architect / Senior Associate Director','Staff Engineer','Expert DevOps Engineer','Senior Technical Lead','Senior Technical Specialist','Technical Architect']:
        job['title']=title;assert evaluate_job(job,f,profile)[0] is None
    job['title']='Software Engineer';assert evaluate_job(job,f,profile)[0]


def test_technical_ml_roles_with_generic_manager_titles_are_related():
    from app.matching import evaluate_job
    j=fixture_job();j.update(title='Assistant Manager',description='Join the Analytics team to build transformer-based foundation models. Design, pretrain and fine-tune deep-learning models using embeddings. 1-4 years of applied machine-learning experience, including meaningful hands-on deep-learning development.')
    result,_=evaluate_job(j,Filters(roles=['GenAI Engineer'],compatible_only=True,experience_max=2.1),{'experience_years':2.1,'skills':['Embeddings','PyTorch','Machine Learning','Deep Learning']})
    assert result and result[1]['match_group']=='related'


def test_strict_alignment_rejects_title_keywords_and_company_boilerplate():
    from app.matching import evaluate_job
    profile={'experience_years':2.1,'skills':['Python','RAG','LLM','Embeddings']}
    filters=Filters(roles=['GenAI Engineer'],compatible_only=True,experience_max=2.1)
    j=fixture_job();j['title']='GenAI Engineer'
    for body in ['Write Python billing reports. Our company is a leader in AI.', 'Develop Python APIs. About us: We build LLM platforms and RAG solutions.', 'Develop features using GitHub Copilot and AI coding assistants. Python required.', 'Maintain network infrastructure with Python. LLM experience is nice-to-have.', 'Knowledge of LLM integration and prompt engineering. Exposure to RAG patterns and enterprise AI integration. Python required.', 'Operate and maintain LLM and agent document-validation workflows using Python and NLP.']:
        j['description']=body;assert evaluate_job(j,filters,profile)[0] is None,body
    j['description']='Build RAG pipelines with Python and vector databases. Integrate LLM APIs and evaluate retrieval quality.'
    result,_=evaluate_job(j,filters,profile);assert result and result[1]['alignment']['label']=='Strong resume match'


def test_strict_alignment_keeps_weak_and_unrelated_roles_out_of_current(client):
    onboard(client);a=db.agent(client.get('/api/session').json()['user']['id']);run=db.uid()
    db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'complete',?)",(run,a['id'],time.time()))
    j=fixture_job();j.update(title='AI Engineer',description='Develop Python billing APIs. Our company is a leader in AI.')
    service.store_jobs([j],time.time());db.execute('INSERT INTO matches VALUES(?,?,?,?,?,?)',(a['id'],j['id'],run,90,db.encode({}),'saved'))
    assert client.get('/api/jobs').json()['total']==0
    assert client.get('/api/jobs?scope=earlier').json()['total']==1
    assert client.get('/api/jobs?status=saved').json()['total']==1


def test_refresh_endpoint_keeps_confirmed_filters_and_does_not_use_chat(client,monkeypatch):
    filters=onboard(client);a=db.agent(client.get('/api/session').json()['user']['id']);before=a['messages'];launched=[]
    monkeypatch.setattr(service,'launch',lambda agent,run:launched.append((agent,run)))
    response=client.post('/api/search',json={},headers=HEADERS);assert response.status_code==200
    after=db.agent(a['user_id']);assert after['filters']==filters and after['messages']==before
    assert len(launched)==1
    assert client.post('/api/search',json={},headers=HEADERS).status_code==409
    assert len(launched)==1


def test_standalone_work_experience_requirement_is_not_lost():
    assert parsing.experience("B.E/B.Tech in CS/IS/AI&ML\n5+ years")["min"]==5
    assert parsing.experience("Founded 30 years ago. A 4 year degree is required.")["min"] is None
