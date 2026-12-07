"""Public-platform breadth, evidence gates and durable background inventory regressions."""
import asyncio,copy,json,time
from datetime import datetime,timezone
import httpx,pytest
from app import db,enterprise,sources,discovery,public_ats,zoho,source_cache,inventory
from app.models import Filters
from app.queue_worker import InventoryRequest


@pytest.fixture
def isolated(tmp_path,monkeypatch):
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','sqlite');monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'coverage.sqlite'))
    monkeypatch.setenv('SEARCH_BACKEND','local');db.init();yield


@pytest.mark.parametrize('url,key',[
    ('https://another-company.zohorecruit.in/jobs/CurrentOpenings/123456789/AI','zoho:another-company:in:CurrentOpenings'),
    ('https://employer.zohorecruit.eu/jobs/Careers','zoho:employer:eu:Careers'),
    ('https://company.zohorecruit.com.au/jobs','zoho:company:com.au:_root'),
    ('https://new-company.recruitee.com/o/python-engineer','recruitee:new-company'),
    ('https://new-company.breezy.hr/p/abc123-python-engineer','breezy:new-company'),
])
def test_platform_tenants_do_not_require_code_changes(url,key):
    assert enterprise.source_from_url(url)==key
    sources.validate_source(key)


@pytest.mark.parametrize('url',[
    'http://employer.zohorecruit.com/jobs/Careers','https://employer.zohorecruit.com.evil.test/jobs/Careers',
    'https://user:pass@employer.zohorecruit.com/jobs/Careers','https://employer.zohorecruit.com:8443/jobs/Careers',
    'https://company.recruitee.com.evil.test','https://127.0.0.1/jobs/Careers','https://api.breezy.hr/',
    'https://accounts.zohorecruit.com/jobs/Careers',
])
def test_discovery_cannot_turn_into_an_arbitrary_host_fetch(url):
    assert enterprise.source_from_url(url) is None


def test_zoho_optional_status_field_and_required_experience():
    row={'id':'123456789012345','Posting_Title':'AI Engineer','Publish':True,'Job_Description':'Build RAG tools in Python.','Work_Experience':'5+ years','Country':'India'}
    j=zoho.job_record('zoho:new-company:in:Careers',row)
    assert j and j['experience']['min']==5 and not j['needs_details']
    assert j['published_at'] is None
    assert zoho.job_record('zoho:new-company:in:Careers',{**row,'Publish':False}) is None
    assert zoho.job_record('zoho:new-company:in:Careers',{**row,'Job_Opening_Status':'Filled'}) is None
    assert zoho.job_record('zoho:new-company:in:Careers',{**row,'Job_Description':''})['needs_details']


def offer(**kw):
    return {'id':123,'slug':'ai-engineer','title':'AI Engineer','company_name':'Verified Public Company','status':'published','description':'Build RAG applications in Python.','requirements':'2 years professional experience.','country_code':'IN','locations':[{'city':'Pune','country':'India','country_code':'IN'}],'published_at':'2026-12-02 18:42:55 UTC','updated_at':'2026-12-03 00:00:00 UTC',**kw}


def test_recruitee_publication_and_sample_or_private_guards():
    j=public_ats.normalize('recruitee:company',offer())
    assert j['published_at']=='2026-12-02T18:42:55+00:00' and j['country_code']=='IN'
    assert '2 years' in j['description']
    assert public_ats.normalize('recruitee:company',offer(status='draft')) is None
    assert public_ats.normalize('recruitee:company',offer(tags=[{'name':'Sample'}])) is None
    assert public_ats.normalize('recruitee:company',offer(published_at=None))['published_at'] is None


def test_breezy_identity_country_and_publication_are_independent_of_state():
    row={'id':'abc123','name':'AI Engineer','url':'https://company.breezy.hr/p/abc123-ai-engineer','company':{'name':'Company'},'published_date':'2026-12-02T14:00:00Z','location':{'city':'Indianapolis','state':{'id':'IN'},'country':{'id':'US','name':'United States'}}}
    j=public_ats.normalize('breezy:company',row)
    assert j['country_code']=='US' and j['needs_details']
    with pytest.raises(ValueError):public_ats.normalize('breezy:company',{**row,'url':'https://evil.test/p/abc123'})
    with pytest.raises(ValueError):public_ats.normalize('breezy:company',{**row,'url':'https://company.breezy.hr/p/abc123wrong'})


def test_recruitee_listing_and_detail_dispatch_validate_same_id(monkeypatch):
    async def fetch(c,url):return {'offers':[offer()]} if url.endswith('/api/offers/') else {'offer':offer(id=999)}
    monkeypatch.setattr(sources,'fetch_json',fetch)
    jobs=asyncio.run(sources.fetch_board(None,'recruitee:company',Filters()))
    assert len(jobs)==1
    with pytest.raises(ValueError):asyncio.run(sources.enrich_date(None,jobs[0]))


def test_cross_platform_discovery_includes_zoho_recruitee_breezy_without_snippet_jobs():
    seen=[]
    class Response:
        content=b'<rss><channel><item><link>https://company.zohorecruit.in/jobs/Careers/123456789/AI</link></item><item><link>https://company.recruitee.com/o/ai-engineer</link></item><item><link>https://company.breezy.hr/p/abc123-ai</link></item></channel></rss>'
        def raise_for_status(self):pass
    class Client:
        async def get(self,url,**kw):seen.append(kw.get('params',{}).get('q',''));return Response()
    keys,_=asyncio.run(discovery.discover(Client(),Filters()))
    assert set(keys)=={'zoho:company:in:Careers','recruitee:company','breezy:company'}
    assert all(any(domain in q for q in seen) for domain in ['zohorecruit.com','zohorecruit.in','recruitee.com','breezy.hr','jobs.smartrecruiters.com'])


def test_only_detail_verified_discovery_is_persisted(isolated):
    report={'id':'recruitee:company','name':'Company','active':True,'listing_detail_verified':False,'evidence_url':'https://company.recruitee.com/o/ai','observed_count':2,'crawl_completeness':'unknown'}
    with pytest.raises(ValueError):discovery.connect_verified(report)
    discovery.connect_verified({**report,'listing_detail_verified':True})
    row=db.query('SELECT * FROM employer_connections')[0]
    assert row['company']=='Company' and row['career_url']==report['evidence_url']
    assert ('recruitee:company','Company') in sources.connected_boards()


def vacancy(identity,detail=True):
    return enterprise.generic_job('breezy:company','Company',str(identity),'Python Engineer','Pune, India','' if detail else 'Build RAG in Python.','https://company.breezy.hr/p/'+str(identity)+'-engineer','2026-12-02',needs_details=detail)


def test_inventory_continues_beyond_first_detail_batch_and_has_no_resume_filter(isolated,monkeypatch):
    listing=enterprise.Listings([vacancy(i) for i in range(85)],completeness='complete',authoritative_total=85)
    listing.as_of=time.time();sent=[];seen=[]
    async def fetch(client,key,filters):
        assert filters.inventory and not filters.roles and not filters.locations
        return listing
    async def enrich(client,job):job.update(description='Build RAG in Python.',needs_details=False);seen.append(job['id']);return job
    async def publish(key,**kw):sent.append(InventoryRequest(source=key,**kw))
    monkeypatch.setattr(source_cache,'fetch',fetch);monkeypatch.setattr(sources,'enrich_date',enrich);monkeypatch.setattr(inventory,'publish',publish)
    r=asyncio.run(inventory.refresh(InventoryRequest(source='breezy:company',day='2026-12-03')))
    assert r['stored']==80 and r['pending']==5 and r['completeness']=='partial' and len(sent)==1
    r2=asyncio.run(inventory.refresh(sent.pop()))
    assert r2['stored']==5 and r2['pending']==0 and len(set(seen))==85 and not sent
    assert db.query('SELECT COUNT(*) n FROM jobs')[0]['n']==85


def test_inventory_follows_listing_checkpoint_and_cache_keys_change(isolated,monkeypatch):
    listing=enterprise.Listings([vacancy(1,False)],completeness='partial',checkpoint={'next_offset':50})
    listing.as_of=time.time();sent=[]
    async def fetch(*a):return listing
    async def publish(key,**kw):sent.append(kw)
    monkeypatch.setattr(source_cache,'fetch',fetch);monkeypatch.setattr(inventory,'publish',publish)
    asyncio.run(inventory.refresh(InventoryRequest(source='breezy:company',day='2026-12-03')))
    assert sent[0]['checkpoint']=={'next_offset':50} and sent[0]['offset']==0
    assert source_cache.key_for('oracle:jpmorgan',inventory.InventoryFilters())!=source_cache.key_for('oracle:jpmorgan',inventory.InventoryFilters(checkpoint={'next_offset':50}))


def test_inventory_refresh_publishes_all_connected_employers(isolated,monkeypatch):
    monkeypatch.setattr(sources,'connected_boards',lambda:[('headcount:public','index'),('recruitee:company','Company'),('breezy:company','Company')]);sent=[]
    async def publish(key=None,**kw):sent.append(key)
    monkeypatch.setattr(inventory,'publish',publish)
    assert asyncio.run(inventory.enqueue_daily())==2
    assert set(sent)=={None,'recruitee:company','breezy:company'}


def test_workable_revalidates_public_widget_rows_and_never_uses_creation_date(monkeypatch):
    from app import workable
    row={'shortcode':'ABC123','title':'AI Engineer','description':'Build RAG applications in Python.','country':'India','city':'Pune','published_on':'2026-12-02','created_at':'2026-12-03'}
    j=workable.normalize('workable:company','Company',row)
    assert j['needs_details'] and j['date_precision']=='day' and j['published_at'].startswith('2026-12-02')
    assert enterprise.source_from_url('https://apply.workable.com/company/j/ABC123')=='workable:company'
    assert enterprise.source_from_url('https://apply.workable.com.evil.test/company/') is None
    assert workable.normalize('workable:company','Company',{**row,'published_on':None})['published_at'] is None
    async def fetch(*a):return {**row,'state':'closed'}
    monkeypatch.setattr(sources,'fetch_json',fetch)
    with pytest.raises(ValueError):asyncio.run(sources.enrich_date(None,j))


def test_corrupt_compressed_snapshot_fetches_again_instead_of_hiding_board(isolated,monkeypatch):
    f=Filters();key='ashby:company';ck=source_cache.key_for(key,f)
    db.execute('INSERT INTO source_snapshots VALUES(?,?,?,?,?,?,?)',(ck,key,time.time(),time.time()+600,b'not-a-zlib-payload','',0))
    j=vacancy(1,False);calls=[]
    async def fetch(client,key,filters):calls.append(key);return enterprise.Listings([j],completeness='unknown')
    monkeypatch.setattr(sources,'fetch_board',fetch)
    result=asyncio.run(source_cache.fetch(None,key,f))
    assert calls==[key] and len(result)==1 and not result.cached


def test_workday_inventory_resumes_listing_pages_instead_of_restarting():
    class Response:
        def __init__(self,offset):self.offset=offset
        def raise_for_status(self):pass
        def json(self):
            return {'total':220,'jobPostings':[{'externalPath':'/job/role-'+str(i),'title':'AI Engineer','locationsText':'Pune, India'} for i in range(self.offset,min(220,self.offset+20))]}
    class Client:
        async def post(self,url,**kw):return Response(kw['json']['offset'])
    f=inventory.InventoryFilters(roles=[],locations=[])
    a=asyncio.run(enterprise.workday(Client(),'workday:company:wd5:careers',f))
    assert len(a)==200 and a.completeness=='partial' and a.checkpoint=={'next_offset':200}
    b=asyncio.run(enterprise.workday(Client(),'workday:company:wd5:careers',f.model_copy(update={'checkpoint':a.checkpoint})))
    assert len(b)==20 and b.completeness=='complete' and not b.checkpoint
    assert not {j['id'] for j in a}&{j['id'] for j in b}


def test_smartrecruiters_inventory_continues_after_five_pages():
    from app import public_sources
    class Response:
        def __init__(self,offset):self.offset=offset
        def raise_for_status(self):pass
        def json(self):return {'totalFound':550,'content':[{'id':str(i),'name':'AI Engineer','company':{'name':'Company'},'location':{'city':'Pune','country':'in'},'releasedDate':'2026-12-03T10:00:00Z'} for i in range(self.offset,min(550,self.offset+100))]}
    class Client:
        async def get(self,url,**kw):return Response(kw['params']['offset'])
    f=inventory.InventoryFilters(roles=[],locations=[])
    a=asyncio.run(public_sources.smartrecruiters(Client(),'smartrecruiters:company',f))
    assert len(a)==500 and a.checkpoint=={'next_offset':500}
    b=asyncio.run(public_sources.smartrecruiters(Client(),'smartrecruiters:company',f.model_copy(update={'checkpoint':a.checkpoint})))
    assert len(b)==50 and b.completeness=='complete' and not b.checkpoint


@pytest.mark.parametrize('address,secondary',[
    ({'postalAddress':{'addressCountry':'India'}},[]),
    ({'postalAddress':{'addressCountry':'United States'}},[{'location':'Remote','address':{'addressCountry':'IN'}}]),
])
def test_ashby_uses_employer_country_evidence_for_remote_eligibility(address,secondary):
    j=sources.normalize('ashby:company',{'title':'AI Engineer','location':'Remote','address':address,'secondaryLocations':secondary,'descriptionPlain':'Build RAG applications in Python.','jobUrl':'https://jobs.ashbyhq.com/company/ai-engineer','publishedAt':'2026-12-03T12:00:00Z'})
    assert j['country_code']=='IN'


def test_genai_resume_can_match_related_ml_without_weakening_exact_matches():
    from app.matching import evaluate_job
    j=enterprise.generic_job('smartrecruiters:test','Test','ml','Machine Learning Engineer','Pune, India','Develop and deploy machine learning models using Python and PyTorch. Train neural networks and evaluate model performance. Required experience: 1-3 years.','https://jobs.smartrecruiters.com/test/ml',datetime.now(timezone.utc).isoformat())
    profile={'skills':['Python','PyTorch','Machine Learning','RAG','LangGraph'],'experience_years':2.2}
    f=Filters(roles=['GenAI Engineer'],locations=['India'],compatible_only=True,resume_match=True,experience_min=1,experience_max=3)
    result,why=evaluate_job(j,f,profile)
    assert result,why
    assert result[1]['match_group']=='related'
    assert result[1]['alignment']['matched_capabilities']==['model training']
    assert evaluate_job(j,f.model_copy(update={'include_related':False}),profile)[0] is None
    assert evaluate_job(j,f,{'skills':['Python','RAG'],'experience_years':2.2})[0] is None


def test_responsibility_headings_after_company_section_are_not_discarded():
    from app.alignment import relevant_sentences
    body='About us\nOur company builds RAG solutions.\nKey Responsibilities\nBuild RAG pipelines with Python.\nIntegrate LLM APIs and evaluate quality.\nBenefits\nOur tools use AI.'
    lines=relevant_sentences(body)
    assert lines==['Build RAG pipelines with Python.','Integrate LLM APIs and evaluate quality.']


def test_advertised_target_upper_range_does_not_exclude_slightly_more_experience():
    from app.matching import filter_job
    j=enterprise.generic_job('smartrecruiters:test','Test','one','AI Engineer','India','Build RAG pipelines using Python. 1-2 years of professional experience.','https://jobs.smartrecruiters.com/test/one',datetime.now(timezone.utc).isoformat())
    f=Filters(roles=['AI Engineer'],compatible_only=True,experience_min=1,experience_max=3)
    okay,reasons=filter_job(j,f,{'experience_years':2.2})
    assert okay and any('target range' in r for r in reasons)
    j['experience']={'min':1,'max':2,'kind':'required','evidence':'Maximum 2 years of professional experience.'}
    assert not filter_job(j,f,{'experience_years':2.2})[0]
    j['experience']={'min':3,'max':None,'kind':'required','evidence':'3+ years of professional experience.'}
    assert not filter_job(j,f,{'experience_years':2.2})[0]


def test_avature_uses_observed_pagination_and_identity_checked_details():
    from app import avature
    listing='<a href="/en_US/externaljobs/JobDetail/123">AI Developer</a>'
    detail='<main><div>Job details</div><h1>AI Developer</h1><div>Job ID</div><div>123</div><div>Posted since</div><div>07-Dec-2026</div><div>Location(s)</div><div>Pune - India</div><h2>Key Responsibilities</h2><p>Build RAG applications using Python and LangGraph. Integrate LLM APIs and evaluate model quality.</p></main>'
    def handler(request):return httpx.Response(200,text=detail if '/JobDetail/' in request.url.path else listing)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            jobs=await avature.fetch(c,'avature:siemens',Filters(roles=[]))
            assert len(jobs)==1 and jobs.completeness=='complete'
            await avature.detail(c,jobs[0])
            assert jobs[0]['published_at'].startswith('2026-12-07') and jobs[0]['date_precision']=='day'
            assert jobs[0]['location']=='Pune - India' and not jobs[0]['needs_details']
            wrong={**jobs[0],'source_id':'999'}
            with pytest.raises(ValueError,match='identifier mismatch'):await avature.detail(c,wrong)
    asyncio.run(run())
    assert enterprise.source_from_url('https://jobs.siemens.com/en_US/externaljobs/SearchJobs')=='avature:siemens'
    assert enterprise.source_from_url('https://jobs.siemens.com.evil.test/') is None


def test_zoho_root_uses_published_canonical_site_for_full_details():
    summary={'id':'123456789012345','Posting_Title':'AI Engineer','Publish':True,'Country':'India'}
    full={**summary,'Job_Description':'Build RAG applications with Python and LangGraph.','Date_Opened':'2026-12-07'}
    root='<script>var clientSessionData = '+json.dumps({'page_name':'Careers'})+';</script>'+"<input id='jobs' value='"+json.dumps([summary])+"'>"
    canonical="<input id='jobs' value='"+json.dumps([full])+"'>"
    paths=[]
    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200,text=root if request.url.path=='/jobs' else canonical)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            jobs=await zoho.fetch(c,'zoho:company:in:_root',Filters())
            assert paths==['/jobs','/jobs/Careers']
            assert not jobs[0]['needs_details'] and jobs[0]['published_at'].startswith('2026-12-07')
            assert '/jobs/Careers/123456789012345/' in jobs[0]['apply_url']
            await zoho.detail(c,jobs[0])
            assert jobs[0]['source']=='zoho:company:in:_root'
    asyncio.run(run())


def test_related_ml_does_not_claim_hardware_specialist_experience():
    from app.matching import evaluate_job
    j=enterprise.generic_job('smartrecruiters:test','Test','arm','Engineer - ML Libraries/ARM','India','Develop and train machine learning models with PyTorch and Python. Build model evaluation pipelines. Required experience: 1-3 years.','https://jobs.smartrecruiters.com/test/arm',datetime.now(timezone.utc).isoformat())
    profile={'skills':['Python','PyTorch','Machine Learning','RAG'],'experience_years':2.2}
    f=Filters(roles=['GenAI Engineer'],compatible_only=True,resume_match=True,experience_min=1,experience_max=3)
    result,reasons=evaluate_job(j,f,profile)
    assert result is None and 'ARM' in reasons[0]


def test_public_index_requests_full_schema_and_prioritizes_technical_roles(monkeypatch):
    from app import broad_jobs
    seen=[]
    async def call(client,name,arguments):
        seen.append(arguments)
        return {'data':[]}
    monkeypatch.delenv('HEADCOUNTLABS_API_KEY',raising=False)
    monkeypatch.setattr(broad_jobs,'public_call',call)
    asyncio.run(broad_jobs.search(None,'headcount:public',Filters(roles=['GenAI Engineer'],locations=['India'])))
    assert seen[0]['view']=='full' and seen[0]['descriptions']=='full'
    assert 'GenAI' in seen[0]['filters']['title_advanced']
    assert 'description_advanced' not in seen[0]['filters']
    assert seen[0]['filters']['country']=='IN'
