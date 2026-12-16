import asyncio,copy,json,time
from datetime import datetime,timezone
import httpx,pytest
from app import db,enterprise,inventory,sources,source_cache,employers,public_sources,additional_sources,avature,targeted_employers
from app.models import Filters
from app.queue_worker import InventoryRequest

@pytest.fixture
def isolated(tmp_path,monkeypatch):
    monkeypatch.setenv('JOBHUNT_DB_BACKEND','sqlite');monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'maintenance.sqlite'))
    monkeypatch.setenv('SEARCH_BACKEND','local');db.init()

def vacancy(i,needs=True):
    return enterprise.generic_job('breezy:company','Company',str(i),'AI Engineer','India','' if needs else 'Build RAG in Python.','https://company.breezy.hr/p/'+str(i),'2026-12-14',needs_details=needs)

def install_worker(monkeypatch,fetch,enrich):
    sent=[]
    async def publish(key,**kw):sent.append(InventoryRequest(source=key,**kw))
    monkeypatch.setattr(source_cache,'fetch',fetch);monkeypatch.setattr(sources,'enrich_date',enrich);monkeypatch.setattr(inventory,'publish',publish)
    return sent

def test_last_page_failed_details_are_retried_and_duplicate_delivery_is_idempotent(isolated,monkeypatch):
    calls=[]
    async def fetch(*args):calls.append('fetch');return enterprise.Listings([vacancy(1)],completeness='complete')
    attempts=[]
    async def enrich(c,j):
        attempts.append(j['id'])
        if len(attempts)==1:raise ValueError('temporary detail failure')
        j.update(description='Build RAG in Python.',needs_details=False);return j
    sent=install_worker(monkeypatch,fetch,enrich);request=InventoryRequest(source='breezy:company',day='2026-12-14')
    first=asyncio.run(inventory.refresh(request))
    assert first['pending']==1 and first['listing_completeness']=='complete' and first['detail_completeness']=='partial'
    assert len(sent)==1
    result=asyncio.run(inventory.refresh(sent.pop()))
    assert result['pending']==0 and result['completeness']=='complete' and result['observed']==1
    assert calls==['fetch'] and len(attempts)==2
    assert asyncio.run(inventory.refresh(request))['stored']==0
    assert len(attempts)==2 and db.query('SELECT count(*) n FROM jobs')[0]['n']==1

def test_exhausted_failed_detail_state_is_retained_not_silently_discarded(isolated,monkeypatch):
    async def fetch(*args):return enterprise.Listings([vacancy(1)],completeness='complete')
    async def enrich(*args):raise ValueError('unverified')
    sent=install_worker(monkeypatch,fetch,enrich);request=InventoryRequest(source='breezy:company',day='2026-12-14')
    result=asyncio.run(inventory.refresh(request))
    while sent:result=asyncio.run(inventory.refresh(sent.pop()))
    assert result['pending']==1 and result['completeness']=='partial'
    state=json.loads(db.query('SELECT value FROM app_meta WHERE key=?',(inventory.progress_key(request.source,request.day),))[0]['value'])
    assert state['done'] and next(iter(state['pending'].values()))['attempts']==3
    assert db.query('SELECT count(*) n FROM jobs')[0]['n']==0

def test_cumulative_unique_observed_count_survives_page_overlap_and_earlier_failures(isolated,monkeypatch):
    async def fetch(c,k,f):
        return enterprise.Listings([vacancy(2),vacancy(3)],completeness='complete') if f.checkpoint else enterprise.Listings([vacancy(1),vacancy(2)],completeness='partial',checkpoint={'next_offset':2})
    attempts={}
    async def enrich(c,j):
        attempts[j['id']]=attempts.get(j['id'],0)+1
        if j['source_id']=='1' and attempts[j['id']]==1:raise ValueError('retry')
        j.update(description='Build RAG in Python.',needs_details=False);return j
    sent=install_worker(monkeypatch,fetch,enrich)
    result=asyncio.run(inventory.refresh(InventoryRequest(source='breezy:company',day='2026-12-14')))
    while sent:result=asyncio.run(inventory.refresh(sent.pop()))
    assert result['observed']==3 and result['verified']==3 and result['completeness']=='complete'
    health=db.query("SELECT * FROM source_health WHERE source_key='breezy:company'")[0]
    assert health['observed_count']==3 and health['crawl_completeness']=='complete'
    assert db.query('SELECT count(*) n FROM jobs')[0]['n']==3

def test_live_progress_lease_blocks_concurrent_inventory_delivery(isolated):
    request=InventoryRequest(source='breezy:company',day='2026-12-14')
    inventory.claim_progress(request,'owner-one')
    from vercel.queue import RetryAfter
    with pytest.raises(RetryAfter):inventory.claim_progress(request,'owner-two')

@pytest.mark.parametrize('bad',[
    {'identifier':{'value':'wrong'}}, {'jobPostingStatus':'closed'}, {'description':'  '},
    {'validThrough':'2000-01-01'}, {'url':'https://other.example/job/123'}
])
@pytest.mark.parametrize('kind',['bofa','career','avature'])
def test_legacy_details_reject_wrong_closed_expired_and_empty_postings(kind,bad):
    key,base,fn={'bofa':('bofa:careers','https://careers.bankofamerica.com',additional_sources.bofa_detail),'career':('successfactors:ey','https://careers.ey.com',public_sources.career_detail),'avature':('avature:siemens','https://jobs.siemens.com',avature.detail)}[kind]
    job=enterprise.generic_job(key,'Company','123','AI Engineer','','',base+'/job/123',needs_details=True)
    row={'@type':'JobPosting','title':'AI Engineer','description':'Build RAG applications in Python.','identifier':{'value':'123'},'url':job['apply_url'],**bad}
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(row)+'</script>'))) as c:
            with pytest.raises(ValueError):await fn(c,job)
            assert job['needs_details']
    asyncio.run(run())

@pytest.mark.parametrize('changes',[{'id':'other'},{'visibility':'PRIVATE'},{'active':False},{'jobAd':{'sections':{}}},{'validThrough':'2000-01-01'},{'postingUrl':'https://jobs.smartrecruiters.com/Company/wrong-id'},{'jobAd':{'sections':{'one':{'text':' '},'two':{'text':''}}}}])
def test_smartrecruiters_checks_identity_visibility_and_body(changes):
    job=vacancy('123');job['source']='smartrecruiters:Company'
    row={'id':'123','visibility':'PUBLIC','jobAd':{'sections':{'jobDescription':{'text':'Build RAG applications in Python.'}}},**changes}
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=row))) as c:
            with pytest.raises(ValueError):await public_sources.smart_detail(c,job)
            assert job['needs_details']
    asyncio.run(run())

def test_workday_empty_description_never_becomes_verified():
    job=enterprise.generic_job('workday:company:wd5:Careers','Company','123','AI Engineer','','','https://company.wd5.myworkdayjobs.com/Careers/job/123',needs_details=True,detail_path='/job/123')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'jobPostingInfo':{'jobDescription':''}}))) as c:
            with pytest.raises(ValueError):await enterprise.workday_detail(c,job)
            assert job['needs_details']
    asyncio.run(run())

@pytest.mark.parametrize('posted,expected',[('2026-12-14','day'),('2026-12-14T00:00:00Z','timestamp'),(None,None)])
def test_phenom_precision_uses_original_format(posted,expected):
    job=targeted_employers.phenom_job({'jobId':'123','title':'AI Engineer','postedDate':posted})
    assert job['date_precision']==expected

def test_inventory_talentbrew_continues_after_cap_and_preserves_failed_page():
    calls=[];fail={4}
    def handler(req):
        page=int(req.url.params.get('page','0'));calls.append(page)
        if page in fail:return httpx.Response(503)
        href=f'/search-jobs?page={page+1}'
        return httpx.Response(200,text=f'<a href="/job/{page}">AI Engineer {page}</a>'+ (f'<a rel="next" href="{href}">Next</a>' if page<5 else ''))
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            f=inventory.InventoryFilters(roles=[])
            first=await public_sources.career_search(c,'talentbrew:barclays',f)
            assert len(first)==4 and first.checkpoint['next_page']==4 and first.completeness=='partial'
            fail.clear()
            last=await public_sources.career_search(c,'talentbrew:barclays',f.model_copy(update={'checkpoint':first.checkpoint}))
            assert len(last)==2 and last.completeness=='complete' and not last.checkpoint
    asyncio.run(run());assert calls==[0,1,2,3,4,4,5]

def test_inventory_successfactors_keeps_continuation_and_repeated_pages_are_partial():
    def handler(req):
        page=int(req.url.params.get('startrow','0'))//25
        return httpx.Response(200,text=f'<div data-total-pages="7"><a href="/job/{page}">AI Engineer</a></div>')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            f=inventory.InventoryFilters(roles=[])
            first=await public_sources.career_search(c,'successfactors:ey',f)
            assert len(first)==5 and first.checkpoint['next_page']==5
            last=await public_sources.career_search(c,'successfactors:ey',f.model_copy(update={'checkpoint':first.checkpoint}))
            assert len(last)==2 and last.completeness=='complete'
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<a href="/job/1">AI Engineer</a><a class="next" href="/search-jobs">Next</a>'))) as c:
            repeated=await public_sources.career_search(c,'talentbrew:barclays',Filters(roles=[]))
            assert len(repeated)==1 and repeated.completeness=='partial'
    asyncio.run(run())

def test_historical_health_seed_is_not_claimed_as_a_current_fetch_and_preserves_live_records(isolated):
    row=db.query("SELECT * FROM source_health WHERE source_key='ashby:cohere'")[0]
    assert row['observed_count']>0 and row['last_verified_at']<time.time()-86400
    employers.record('ashby:cohere',7,completeness='partial',notices=['Live check'])
    employers.seed_health()
    row=db.query("SELECT * FROM source_health WHERE source_key='ashby:cohere'")[0]
    assert row['observed_count']==7 and row['crawl_completeness']=='partial' and json.loads(row['notices'])==['Live check']


def test_inventory_publish_failure_keeps_resume_position_and_counts(isolated,monkeypatch):
    listing=enterprise.Listings([vacancy(i) for i in range(85)],completeness='complete');listing.as_of=time.time()
    async def fetch(*args):return listing
    checked=[]
    async def enrich(c,j):j.update(description='Build RAG in Python.',needs_details=False);checked.append(j['id']);return j
    sent=install_worker(monkeypatch,fetch,enrich)
    async def fail(*a,**kw):raise RuntimeError('queue unavailable')
    monkeypatch.setattr(inventory,'publish',fail)
    request=InventoryRequest(source='breezy:company',day='2026-12-14')
    with pytest.raises(RuntimeError,match='queue unavailable'):asyncio.run(inventory.refresh(request))
    result=asyncio.run(inventory.refresh(request))
    assert result['stored']==5 and result['observed']==85 and result['verified']==85 and result['completeness']=='complete'
    assert len(checked)==85 and len(set(checked))==85
    duplicate=asyncio.run(inventory.refresh(request))
    assert duplicate['stored']==0 and duplicate['observed']==85

def test_inventory_part_limit_remains_partial_when_jobs_are_unprocessed(isolated,monkeypatch):
    async def fetch(*a):return enterprise.Listings([vacancy(i) for i in range(85)],completeness='complete')
    async def enrich(c,j):j.update(description='Build RAG in Python.',needs_details=False);return j
    sent=install_worker(monkeypatch,fetch,enrich)
    result=asyncio.run(inventory.refresh(InventoryRequest(source='breezy:company',day='2026-12-14',part=250)))
    assert result['stored']==80 and result['pending']==5 and result['completeness']=='partial' and not sent


def test_inventory_cache_does_not_overwrite_cumulative_source_health(isolated,monkeypatch):
    employers.record('breezy:company',100,completeness='partial')
    async def fetch(*args):return enterprise.Listings([vacancy(1,needs=False)],completeness='partial',checkpoint={'next_page':2})
    monkeypatch.setattr(sources,'fetch_board',fetch)
    async def run():
        async with httpx.AsyncClient() as client:
            await source_cache.fetch(client,'breezy:company',inventory.InventoryFilters(roles=[]))
    asyncio.run(run())
    assert db.query("SELECT observed_count FROM source_health WHERE source_key='breezy:company'")[0]['observed_count']==100
