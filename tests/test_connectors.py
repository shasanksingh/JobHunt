import asyncio,json
from html import escape
from pathlib import Path
import httpx
import pytest
from app import sources,enterprise,eightfold,icims,darwinbox,source_cache
from app.models import Filters
from app.portal_support import page,detail,safe_url

def run(coro):return asyncio.run(coro)
def payload(rows,count=2):return '<code id="smartApplyData">'+escape(json.dumps({'domain':'microsoft.com','positions':rows,'count':count}))+'</code>'
def position(i,**extra):return {'id':i,'name':'AI Engineer','locations':['Bengaluru, India'],'canonicalPositionUrl':f'https://apply.careers.microsoft.com/careers/job/{i}','t_create':1795704976,'t_update':1795756644,**extra}

def test_eightfold_real_pagination_and_date_provenance():
    calls=[]
    def handle(req):
        calls.append(req)
        if req.url.path=='/careers/embed':return httpx.Response(200,text=payload([position(1)],2))
        assert req.url.path=='/api/apply/v2/jobs'
        assert req.url.params['start']=='1' and req.url.params['domain']=='microsoft.com'
        return httpx.Response(200,json={'positions':[position(2)]})
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            jobs=await eightfold._search(client,'eightfold:microsoft',Filters(),'AI')
            assert len(jobs)==2 and not jobs.notices
            assert all(j['published_at'] is None and j['needs_details'] for j in jobs)
            assert jobs[0]['updated_at'] and jobs[0]['record_created_at']
    run(check());assert len(calls)==2

def test_eightfold_private_foreign_and_repeat_handling():
    rows=[position(1),position(2,isPrivate=True),position(3,canonicalPositionUrl='https://other.test/careers/job/3')]
    def handle(req):return httpx.Response(200,text=payload(rows,20)) if req.url.path.endswith('embed') else httpx.Response(200,json={'positions':rows})
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as c:
            jobs=await eightfold._search(c,'eightfold:microsoft',None,'')
            assert len(jobs)==1 and any('repeated' in n for n in jobs.notices)
    run(check())

def test_eightfold_keeps_first_page_on_rate_limit():
    def handle(req):return httpx.Response(200,text=payload([position(1)],30)) if req.url.path.endswith('embed') else httpx.Response(429)
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as c:
            jobs=await eightfold._search(c,'eightfold:microsoft',None,'');assert len(jobs)==1 and jobs.notices
    run(check())

def test_icims_ids_and_next_query_are_preserved():
    base='https://india-appliedsystems.icims.com'
    def handle(req):
        if 'pr' not in req.url.params:
            return httpx.Response(200,text=f'<div>iCIMS</div><a href="{base}/jobs/7883/ai-engineer/job">AI Engineer</a><link rel="next" href="{base}/jobs/search?pr=1&amp;in_iframe=1&amp;searchKeyword=AI">')
        assert req.url.params['pr']=='1' and req.url.params['searchKeyword']=='AI'
        return httpx.Response(200,text=f'<div>iCIMS</div><a href="{base}/jobs/7884/data-engineer/job">Data Engineer</a>')
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as c:
            jobs=await icims._search(c,'icims:india-appliedsystems',None,'AI')
            assert {j['source_id'] for j in jobs}=={'7883','7884'}
            assert len({j['id'] for j in jobs})==2 and not jobs.notices
    run(check())

@pytest.mark.parametrize('url',['https://127.0.0.1/job/1','https://india-appliedsystems.icims.com.evil.test/job/1','https://x:pass@india-appliedsystems.icims.com/jobs/1','http://india-appliedsystems.icims.com/jobs/1','https://india-appliedsystems.icims.com:444/jobs/1'])
def test_detail_host_boundary(url):
    with pytest.raises(ValueError):safe_url(url,'https://india-appliedsystems.icims.com')

def test_redirect_cannot_leave_employer_host():
    calls=[]
    def handle(req):calls.append(str(req.url));return httpx.Response(302,headers={'location':'https://127.0.0.1/private'})
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as c:
            with pytest.raises(ValueError):await page(c,'https://india-appliedsystems.icims.com/jobs/1','https://india-appliedsystems.icims.com')
    run(check());assert len(calls)==1

def test_detail_selects_correct_job_and_preserves_identity():
    base='https://apply.careers.microsoft.com';job=enterprise.generic_job('eightfold:microsoft','Microsoft','123','AI Engineer','','',base+'/careers/job/123',needs_details=True)
    data=[{'@type':'JobPosting','url':base+'/careers/job/999','title':'Wrong','description':'Wrong job'}, {'@type':'JobPosting','url':job['apply_url'],'title':'AI Engineer','description':'Build RAG services in Python with FastAPI.','datePosted':'2026-11-28T05:00:00Z'}]
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(data)+'</script>'))) as c:
            result=await detail(c,job,base);assert result['source_id']=='123' and result['title']=='AI Engineer'
            assert result['published_at']=='2026-11-28T05:00:00+00:00' and not result['needs_details']
    run(check())

def test_unknown_darwinbox_page_is_failure_not_empty_success():
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<html><title>Login</title></html>'))) as c:
            with pytest.raises(ValueError,match='unavailable'):await darwinbox.search(c,'darwinbox:bigbasket',None)
    run(check())

def test_source_routes_are_supported_and_caches_separate_coverage():
    for url,key in [('https://apply.careers.microsoft.com/careers','eightfold:microsoft'),('https://india-appliedsystems.icims.com/jobs/7883/ai/job','icims:india-appliedsystems'),('https://bigbasket.darwinbox.in/ms/candidate/careers','darwinbox:bigbasket')]:
        assert enterprise.source_from_url(url)==key;assert sources.validate_source(key)
    assert enterprise.source_from_url('https://india-appliedsystems.icims.com.evil.test/jobs') is None
    assert enterprise.source_from_url('https://jobs.citi.com') is None
    a=Filters(include_related=True);b=Filters(include_related=False)
    assert source_cache.key_for('eightfold:microsoft',a)!=source_cache.key_for('eightfold:microsoft',b)
    assert source_cache.key_for('ashby:openai',a)==source_cache.key_for('ashby:openai',b)

def test_unverified_registry_entries_are_not_default_feeds():
    rows=json.loads((Path(__file__).resolve().parents[1]/'data/source-registry.json').read_text())
    active=dict(sources.BOARDS)
    assert all(r['id'] not in active for r in rows if not r['active'])
    assert all(r.get('evidence_url') and r.get('verified_at') for r in rows if r['active'] and not r['previously_configured'])

def test_new_connector_entrypoints_call_existing_search_helper(monkeypatch):
    async def fake(c,k,f,t):return enterprise.Listings()
    monkeypatch.setattr(eightfold,'_search',fake);monkeypatch.setattr(icims,'_search',fake)
    assert run(eightfold.search(None,'eightfold:microsoft',Filters()))==[]
    assert run(icims.search(None,'icims:india-appliedsystems',Filters()))==[]


def test_eightfold_pcsx_pagination_details_and_date_provenance():
    calls=[]
    def pcsx_payload(rows,count=2):
        return '<code id="smartApplyData">'+escape(json.dumps({'domain':'microsoft.com','isPcsEnabled':True,'positions':rows,'count':count}))+'</code>'
    def handle(req):
        calls.append(req.url.path)
        assert req.url.path!='/api/apply/v2/jobs'
        if req.url.path=='/careers/embed':
            return httpx.Response(200,text=pcsx_payload([position(1)],2))
        if req.url.path=='/api/pcsx/search':
            start=int(req.url.params['start'])
            assert req.url.params['domain']=='microsoft.com'
            row={'id':start+1,'name':'GenAI Engineer','locations':['Hyderabad, India'],'postedTs':1796083200 if start==0 else 1796135153,'creationTs':1795654967,'workLocationOption':'hybrid','positionUrl':f'/careers/job/{start+1}'}
            return httpx.Response(200,json={'status':200,'data':{'count':2,'positions':[row]}})
        if req.url.path=='/api/pcsx/position_details':
            return httpx.Response(200,json={'status':200,'data':{'id':2,'postedTs':1796135153,'locations':['Hyderabad, India'],'workLocationOption':'hybrid','jobDescription':'<p>Build RAG workflows in Python. Minimum 2 years of experience.</p>'}})
        raise AssertionError(f'Unexpected request: {req.url}')
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            jobs=await eightfold._search(client,'eightfold:microsoft',Filters(),'AI')
            assert len(jobs)==2 and not jobs.notices
            by_id={j['source_id']:j for j in jobs}
            assert by_id['1']['date_precision']=='timestamp' and by_id['2']['date_precision']=='timestamp'
            assert by_id['1']['record_created_at']==1795654967 and by_id['2']['workplace']=='hybrid'
            detailed=await eightfold.eightfold_detail(client,by_id['2'])
            assert not detailed['needs_details'] and detailed['experience']['min']==2
            assert 'RAG' in detailed['description']
    run(check())
    assert '/api/pcsx/search' in calls and '/api/pcsx/position_details' in calls


def test_eightfold_pcsx_direct_portal_and_repeat_guard():
    def handle(req):
        assert req.url.path=='/api/pcsx/search' and req.url.params['domain']=='qualcomm.com'
        return httpx.Response(200,json={'status':200,'data':{'count':50,'positions':[{'id':99,'name':'ML Engineer','locations':['Bengaluru, India'],'postedTs':1796083200,'positionUrl':'/careers/job/99'}]}})
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            jobs=await eightfold._search(client,'eightfold:qualcomm',Filters(),'AI')
            assert len(jobs)==1 and any('repeated' in n for n in jobs.notices)
    run(check())


def test_rippling_public_api_listing_and_detail_preserves_date_provenance():
    from app import targeted_employers
    uuid='a1b2c3d4-e5f6-4789-abcd-1234567890ef'
    def handle(req):
        if req.url.path==f'/platform/api/ats/v1/board/rippling/jobs':
            return httpx.Response(200,json=[{'uuid':uuid,'name':'AI Engineer','url':f'https://ats.rippling.com/rippling/jobs/{uuid}','workLocation':{'label':'Bengaluru, India'}}])
        if req.url.path==f'/platform/api/ats/v1/board/rippling/jobs/{uuid}':
            return httpx.Response(200,json={'uuid':uuid,'name':'AI Engineer','companyName':'Rippling','workLocations':['Bengaluru, India'],'description':{'company':'About us','role':'<p>Develop LLM agents in Python. 2+ years of experience.</p>'},'createdOn':'2026-11-20T10:00:00Z','jsonLd':None,'unlistedFromSearch':False})
        raise AssertionError(f'Unexpected {req.url}')
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            jobs=await targeted_employers.rippling(client,'rippling:rippling',Filters())
            assert len(jobs)==1 and jobs[0]['needs_details']
            job=await targeted_employers.detail(client,jobs[0])
            assert not job['needs_details'] and job['published_at'] is None and job['record_created_at']=='2026-11-20T10:00:00Z'
            assert job['experience']['min']==2 and 'About us' not in job['description']
    run(check())
    assert enterprise.source_from_url('https://ats.rippling.com/rippling/jobs')=='rippling:rippling'
    assert sources.validate_source('rippling:rippling')


def test_phenom_multi_term_does_not_false_positive_on_cross_term_overlap():
    from app import targeted_employers
    def handle(req):
        payload={'eagerLoadRefineSearch':{'totalHits':1,'data':{'jobs':[{'jobId':'P-101','title':'GenAI Engineer','location':'Mumbai, India','postedDate':'2026-11-30T00:00:00.000+0000'}]}}}
        return httpx.Response(200,text='phApp.ddo = '+json.dumps(payload)+';')
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            jobs=await targeted_employers.phenom(client,'phenom:idfcfirst',Filters(roles=['Gen AI Engineer'],include_related=False))
            assert len(jobs)==1 and not jobs.notices
    run(check())


def test_expanded_search_retains_earlier_variant_when_later_variant_fails():
    from app import large_employers
    calls=[]
    async def fetch(client,key,filters,term):
        calls.append(term)
        if len(calls)>1:raise httpx.ReadTimeout('Timeout on second variant')
        return enterprise.Listings([enterprise.generic_job(key,'Oracle','1','AI Engineer','India','','https://example.com/1')])
    async def check():
        res=await large_employers.expanded_search(None,'oracle:oracle',Filters(roles=['Gen AI Engineer'],include_related=False),fetch)
        assert len(res)==1 and res.notices
    run(check())


def test_eightfold_detail_rejects_mismatched_id_and_private_without_fallback():
    base='https://apply.careers.microsoft.com'
    job=enterprise.generic_job('eightfold:microsoft','Microsoft','123','AI Engineer','','',base+'/careers/job/123',needs_details=True,pcsx_domain='microsoft.com')
    calls=[]
    def mismatch_handler(req):
        calls.append(req.url.path)
        if req.url.path=='/api/pcsx/position_details':
            return httpx.Response(200,json={'status':200,'data':{'id':999,'isPrivate':True,'jobDescription':'Wrong job description'}})
        return httpx.Response(200,text='<script type="application/ld+json">'+json.dumps({'@type':'JobPosting','url':base+'/careers/job/123','title':'AI Engineer','description':'Fallback should not run for mismatched/private'})+'</script>')
    async def check_mismatch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mismatch_handler)) as c:
            with pytest.raises(ValueError):await eightfold.eightfold_detail(c,dict(job))
    run(check_mismatch())
    assert calls==['/api/pcsx/position_details']

    calls.clear()
    def private_handler(req):
        calls.append(req.url.path)
        if req.url.path=='/api/pcsx/position_details':
            return httpx.Response(200,json={'status':200,'data':{'id':123,'isPrivate':True,'jobDescription':'Private job'}})
        return httpx.Response(200,text='<script type="application/ld+json">'+json.dumps({'@type':'JobPosting','url':base+'/careers/job/123','title':'AI Engineer','description':'Fallback must not reinstate private job'})+'</script>')
    async def check_private():
        async with httpx.AsyncClient(transport=httpx.MockTransport(private_handler)) as c:
            with pytest.raises(ValueError):await eightfold.eightfold_detail(c,dict(job))
    run(check_private())
    assert calls==['/api/pcsx/position_details']


def test_rippling_detail_rejects_empty_description_and_mismatched_uuid():
    from app import targeted_employers
    uuid='a1b2c3d4-e5f6-4789-abcd-1234567890ef'
    job=enterprise.generic_job('rippling:rippling','Rippling',uuid,'AI Engineer','India','',f'https://ats.rippling.com/rippling/jobs/{uuid}',needs_details=True)
    def empty_handler(req):
        if req.url.path.startswith('/platform/api/'):
            return httpx.Response(200,json={'uuid':uuid,'name':'AI Engineer','companyName':'Rippling','workLocations':['Bengaluru, India'],'description':{'company':'About','role':''},'url':f'https://ats.rippling.com/rippling/jobs/{uuid}','unlistedFromSearch':False})
        return httpx.Response(200,text='<script id="__NEXT_DATA__" type="application/json">'+json.dumps({'props':{'pageProps':{'apiData':{'jobPost':{'uuid':uuid,'name':'AI Engineer','description':{'role':''}}}}}})+'</script>')
    async def check_empty():
        sample=dict(job)
        async with httpx.AsyncClient(transport=httpx.MockTransport(empty_handler)) as c:
            with pytest.raises(ValueError):await targeted_employers.detail(c,sample)
        assert sample['needs_details'] is True and sample['description']==''
    run(check_empty())

    def mismatch_handler(req):
        return httpx.Response(200,json={'uuid':'ffffffff-ffff-4fff-8fff-ffffffffffff','name':'Wrong','description':{'role':'Wrong description'},'url':'https://ats.rippling.com/other/jobs/ffffffff-ffff-4fff-8fff-ffffffffffff'})
    async def check_mismatch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mismatch_handler)) as c:
            with pytest.raises(ValueError):await targeted_employers.detail(c,dict(job))
    run(check_mismatch())


def test_oracle_repeated_pages_report_partial_and_preserves_first_page_on_timeout():
    from app import large_employers
    def repeat_handler(req):
        return httpx.Response(200,json={'items':[{'TotalJobsCount':3,'requisitionList':[{'Id':'1','Title':'AI Engineer','PrimaryLocation':'Bengaluru, India','PrimaryLocationCountry':'IN','PostedDate':'2026-11-30'}]}]})
    async def check_repeat():
        async with httpx.AsyncClient(transport=httpx.MockTransport(repeat_handler)) as c:
            res=await large_employers._oracle_query(c,'oracle:jpmc',Filters(),'AI')
            assert len(res)==1 and res.completeness=='partial' and any('repeat' in n.lower() for n in res.notices)
    run(check_repeat())

    def timeout_after_page0(req):
        finder=req.url.params['finder']
        if 'offset=0' in finder:
            return httpx.Response(200,json={'items':[{'TotalJobsCount':120,'requisitionList':[{'Id':'10','Title':'GenAI Engineer','PrimaryLocation':'Bengaluru, India','PrimaryLocationCountry':'IN','PostedDate':'2026-11-30'}]}]})
        raise httpx.ReadTimeout('Simulated page 2 timeout')
    async def check_timeout():
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_after_page0)) as c:
            res=await large_employers.oracle(c,'oracle:jpmc',Filters(roles=['Gen AI Engineer'],include_related=False))
            assert len(res)==1 and res.completeness=='partial' and res.notices
    run(check_timeout())

    async def check_cancel():
        async def cancelled(*args):raise asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await large_employers.expanded_search(None,'oracle:jpmc',Filters(),cancelled)
    run(check_cancel())


def test_eightfold_date_precision_workplace_and_location_structures():
    def handle(req):
        if req.url.path=='/careers/embed':
            rows=[
                {'id':1,'name':'Legacy Remote','locations':[{'city':'Bengaluru','country':'India'}],'canonicalPositionUrl':'https://apply.careers.microsoft.com/careers/job/1','datePosted':'2026-11-30T00:00:00Z','work_location_option':'remote'},
                {'id':2,'name':'Legacy DateOnly','locations':['Hyderabad, India'],'canonicalPositionUrl':'https://apply.careers.microsoft.com/careers/job/2','datePosted':'2026-11-30','work_location_option':'hybrid'},
            ]
            return httpx.Response(200,text=payload(rows,2))
        raise AssertionError(req.url)
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as c:
            jobs=await eightfold._search(c,'eightfold:microsoft',Filters(),'AI')
            by_id={j['source_id']:j for j in jobs}
            assert by_id['1']['date_precision']=='timestamp'
            assert by_id['1']['workplace']=='remote'
            assert by_id['1']['location']=='Bengaluru, India'
            assert '{' not in by_id['1']['location']
            assert by_id['2']['date_precision']=='day'
            assert by_id['2']['workplace']=='hybrid'
    run(check())


def test_source_cache_tracks_completeness_and_failure_category(tmp_path,monkeypatch):
    from app import source_cache,db
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'cache.sqlite'))
    db.init(interrupt_runs=False)
    async def partial_board(c,k,f):
        return enterprise.Listings([enterprise.generic_job(k,'Netflix','1','AI Engineer','India','Build RAG with Python','https://explore.jobs.netflix.net/careers/job/1')],notices=['Some pages unavailable'],completeness='partial',authoritative_total=50,pages_completed=1,truncated=True)
    monkeypatch.setattr(sources,'fetch_board',partial_board)
    async def check():
        async with httpx.AsyncClient() as c:
            res=await source_cache.fetch(c,'eightfold:netflix',Filters())
            assert res.completeness=='partial' and res.authoritative_total==50 and res.truncated
            cached=await source_cache.fetch(c,'eightfold:netflix',Filters())
            assert cached.cached and cached.completeness=='partial' and cached.authoritative_total==50
    run(check())
    health=db.query("SELECT * FROM source_health WHERE source_key='eightfold:netflix'")[0]
    assert health['identity_verified']==1 and health['crawl_completeness']=='partial' and health['authoritative_total']==50
    prev_verified=health['last_verified_at']
    db.execute("DELETE FROM source_snapshots WHERE source='eightfold:netflix'")
    async def fail_429(c,k,f):
        resp=httpx.Response(429,request=httpx.Request('GET','https://explore.jobs.netflix.net'))
        raise httpx.HTTPStatusError('429',request=resp.request,response=resp)
    monkeypatch.setattr(sources,'fetch_board',fail_429)
    async def check_fail():
        async with httpx.AsyncClient() as c:
            with pytest.raises(httpx.HTTPStatusError):await source_cache.fetch(c,'eightfold:netflix',Filters())
    run(check_fail())
    health2=db.query("SELECT * FROM source_health WHERE source_key='eightfold:netflix'")[0]
    assert health2['failure_category']=='rate_limited' and health2['last_verified_at']==prev_verified


def test_portal_detail_rejects_mismatched_explicit_url_and_expired_job():
    base='https://apply.careers.microsoft.com'
    job=enterprise.generic_job('eightfold:microsoft','Microsoft','123','AI Engineer','','',base+'/careers/job/123',needs_details=True)
    wrong=[{'@type':'JobPosting','url':base+'/careers/job/999','identifier':'999','title':'Wrong','description':'Wrong desc'}]
    expired=[{'@type':'JobPosting','url':base+'/careers/job/123','identifier':'123','title':'AI Engineer','description':'Expired desc','validThrough':'2020-01-01T00:00:00Z'}]
    slug_match=[{'@type':'JobPosting','url':base+'/careers/job/123-ai-engineer-pune?domain=microsoft.com','title':'AI Engineer','description':'Valid slug desc','jobLocation':{'address':{'addressLocality':'Kolkata','addressCountry':{'@type':'Country','name':'IN'}}}}]
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(wrong)+'</script>'))) as c:
            with pytest.raises(ValueError):await detail(c,dict(job),base)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(expired)+'</script>'))) as c:
            with pytest.raises(ValueError,match='expired'):await detail(c,dict(job),base)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(slug_match)+'</script>'))) as c:
            res=await detail(c,dict(job),base)
            assert res['location']=='Kolkata, IN' and '{' not in res['location']
    run(check())


def test_fair_scheduler_interleaves_providers_and_prioritizes_stalest(tmp_path,monkeypatch):
    from app import service,db
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'sched.sqlite'))
    db.init(interrupt_runs=False)
    import time
    now=time.time()
    db.execute("INSERT INTO source_snapshots VALUES('k1','oracle:a',?,?,?,?,0)",(now-900,now-100,b'x',''))
    db.execute("INSERT INTO source_snapshots VALUES('k2','oracle:b',?,?,?,?,0)",(now-700,now-50,b'x',''))
    db.execute("INSERT INTO source_snapshots VALUES('k3','greenhouse:c',?,?,NULL,'429',?)",(0,0,now+300))
    cached,live,deferred=service._schedule_boards(['oracle:b','oracle:a','greenhouse:c','greenhouse:d','ashby:e'],Filters())
    assert deferred==[('greenhouse:c','backoff')]
    assert cached==[]
    assert live[0] in ('greenhouse:d','ashby:e','oracle:a')
    assert set(live[:3])=={'greenhouse:d','ashby:e','oracle:a'}
    assert live.index('oracle:a')<live.index('oracle:b')


def test_admin_health_exposes_completeness_without_leaking_to_session(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from app import db,employers
    from app.main import app,ORIGIN
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'admin.sqlite'))
    with TestClient(app,base_url=ORIGIN) as client:
        assert client.get('/api/session').json()['sources']==[]
        r=client.post('/api/register',json={'email':'user@example.test','password':'Strong test password 123!','password_confirm':'Strong test password 123!','name':'Regular','recovery_question':'nickname','recovery_answer':'Silver comet'},headers={'Origin':ORIGIN})
        assert r.status_code==200
        assert client.get('/api/admin/employers').status_code==403
        uid=client.get('/api/session').json()['user']['id']
        db.execute("INSERT INTO user_roles VALUES(?,'admin')",(uid,))
        employers.record('eightfold:netflix',count=10,completeness='partial',authoritative_total=455,pub_available=True,identity_verified=True,listing_detail_verified=True,notices=['Partial'])
        health=client.get('/api/admin/employers').json()
        assert health['completeness'] and health['source_health']
        row=next(x for x in health['source_health'] if x['source_key']=='eightfold:netflix')
        assert row['crawl_completeness']=='partial' and row['authoritative_total']==455 and row['observed_count']==10


def test_portal_detail_rejects_conflicting_identifier_when_url_absent():
    base='https://apply.careers.microsoft.com'
    job=enterprise.generic_job('eightfold:microsoft','Microsoft','123','AI Engineer','','',base+'/careers/job/123',needs_details=True)
    no_url_wrong_id=[{'@type':'JobPosting','identifier':'999','title':'Wrong Job','description':'Description for wrong job 999'}]
    no_url_match_id=[{'@type':'JobPosting','identifier':'123','title':'Right Job','description':'Description for job 123'}]
    url_match_prop={'@type':'JobPosting','url':'https://search.jobs.barclays/job/chennai/kyc/13015/104','identifier':{'@type':'PropertyValue','name':'Job ID','value':'JR-001'},'title':'KYC','description':'Valid Barclays description'}
    b_job=enterprise.generic_job('talentbrew:barclays','Barclays','https://search.jobs.barclays/job/chennai/kyc/13015/104','KYC','','','https://search.jobs.barclays/job/chennai/kyc/13015/104',needs_details=True)
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(no_url_wrong_id)+'</script>'))) as c:
            with pytest.raises(ValueError):await detail(c,dict(job),base)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(no_url_match_id)+'</script>'))) as c:
            res=await detail(c,dict(job),base);assert res['title']=='Right Job' and not res['needs_details']
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='<script type="application/ld+json">'+json.dumps(url_match_prop)+'</script>'))) as c:
            res=await detail(c,dict(b_job),'https://search.jobs.barclays');assert res['title']=='KYC' and not res['needs_details']
    run(check())


def test_paged_collect_detects_shortfall_premature_empty_and_parser_losses():
    from app import large_employers
    def empty_after_one(req):
        finder=req.url.params['finder']
        if 'offset=0' in finder:
            return httpx.Response(200,json={'items':[{'TotalJobsCount':3,'requisitionList':[{'Id':'1','Title':'AI Engineer','PrimaryLocation':'Bengaluru, India','PrimaryLocationCountry':'IN','PostedDate':'2026-11-30'}]}]})
        return httpx.Response(200,json={'items':[{'TotalJobsCount':3,'requisitionList':[]}]})
    async def check_shortfall():
        async with httpx.AsyncClient(transport=httpx.MockTransport(empty_after_one)) as c:
            res=await large_employers._oracle_query(c,'oracle:jpmc',Filters(),'AI')
            assert len(res)==1 and res.completeness=='partial' and res.truncated
            assert res.notices and res.checkpoint and res.checkpoint['next_offset']==1
    run(check_shortfall())

    def parser_loss_handler(req):
        return httpx.Response(200,json={'items':[{'TotalJobsCount':2,'requisitionList':[{'Id':'1','Title':'AI Engineer','PrimaryLocation':'India'},{'Id':'bad/id!','Title':'Broken','PrimaryLocation':'India'}]}]})
    async def check_loss():
        async with httpx.AsyncClient(transport=httpx.MockTransport(parser_loss_handler)) as c:
            res=await large_employers._oracle_query(c,'oracle:jpmc',Filters(),'AI')
            assert len(res)==1 and res.completeness=='partial' and res.notices
    run(check_loss())


def test_unknown_completeness_not_upgraded_to_complete(tmp_path,monkeypatch):
    from app import source_cache,db
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'unknown.sqlite'))
    db.init(interrupt_runs=False)
    async def unknown_board(c,k,f):
        return enterprise.Listings([enterprise.generic_job(k,'Example','1','AI Engineer','India','Build RAG with Python','https://example.com/1')],completeness='unknown')
    monkeypatch.setattr(sources,'fetch_board',unknown_board)
    async def check():
        async with httpx.AsyncClient() as c:
            res=await source_cache.fetch(c,'ashby:openai',Filters())
            assert res.completeness=='unknown'
    run(check())
    health=db.query("SELECT crawl_completeness FROM source_health WHERE source_key='ashby:openai'")[0]
    assert health['crawl_completeness']=='unknown'


def test_inventory_resume_retries_partial_and_failed_details(tmp_path,monkeypatch):
    import importlib.util
    from app import db
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'inv.sqlite'))
    db.init(interrupt_runs=False)
    spec=importlib.util.spec_from_file_location('index_employers',Path(__file__).resolve().parents[1]/'tools/index-employers.py')
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    monkeypatch.chdir(tmp_path)
    (tmp_path/'.local').mkdir()
    monkeypatch.setattr(sources,'connected_boards',lambda:[('greenhouse:done','DoneCo'),('oracle:jpmc','JPMC')])
    calls=[]
    fail_detail={'flag':True}
    async def fake_fetch(c,k,f):
        calls.append(('fetch',k,getattr(f,'checkpoint',None)))
        if k=='greenhouse:done':
            return enterprise.Listings([enterprise.generic_job(k,'DoneCo','1','AI','India','Build RAG','https://example.com/1',published='2026-11-30T10:00:00Z')],completeness='complete',authoritative_total=1,pages_completed=1)
        return enterprise.Listings([enterprise.generic_job(k,'JPMC','10','AI','India','','https://example.com/10',needs_details=True)],completeness='partial',authoritative_total=5,pages_completed=1,truncated=True,checkpoint={'term':'','next_offset':1})
    async def fake_enrich(c,job):
        calls.append(('detail',job['source_id']))
        if fail_detail['flag']:raise ValueError('Temporary detail failure')
        job['description']='Build RAG pipelines in Python.';job['needs_details']=False
        return job
    monkeypatch.setattr(sources,'fetch_board',fake_fetch)
    monkeypatch.setattr(sources,'enrich_date',fake_enrich)
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py'])
    run(mod.main())
    ckpt=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'greenhouse:done' in ckpt['completed']
    assert 'oracle:jpmc' not in ckpt['completed'] and 'oracle:jpmc' in ckpt['partial']
    calls.clear();fail_detail['flag']=False
    async def complete_jpmc(c,k,f):
        calls.append(('fetch',k,getattr(f,'checkpoint',None)))
        return enterprise.Listings([enterprise.generic_job(k,'JPMC','10','AI','India','','https://example.com/10',needs_details=True)],completeness='complete',authoritative_total=1,pages_completed=1)
    monkeypatch.setattr(sources,'fetch_board',complete_jpmc)
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py','--resume'])
    run(mod.main())
    assert not any(c[0]=='fetch' and c[1]=='greenhouse:done' for c in calls)
    assert any(c[0]=='fetch' and c[1]=='oracle:jpmc' for c in calls)
    ckpt2=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'oracle:jpmc' in ckpt2['completed'] and 'oracle:jpmc' not in ckpt2['partial']


def _load_index_employers(tmp_path,monkeypatch):
    import importlib.util
    from app import db
    monkeypatch.setenv('JOBHUNT_DB',str(tmp_path/'inv.sqlite'))
    db.init(interrupt_runs=False)
    spec=importlib.util.spec_from_file_location('index_employers',Path(__file__).resolve().parents[1]/'tools/index-employers.py')
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    monkeypatch.chdir(tmp_path)
    (tmp_path/'.local').mkdir(exist_ok=True)
    return mod,db


def test_inventory_resume_reproduces_partial_pagination_with_skipped_failed_job(tmp_path,monkeypatch):
    mod,db=_load_index_employers(tmp_path,monkeypatch)
    monkeypatch.setattr(sources,'connected_boards',lambda:[('oracle:jpmc','JPMC')])
    def mk_job(jid):
        return enterprise.generic_job('oracle:jpmc','JPMC',str(jid),f'AI Role {jid}','India','',f'https://example.com/{jid}',published='2026-11-30T10:00:00Z',needs_details=True)

    phase={'step':1}
    detail_calls=[]
    async def fake_fetch(c,k,f):
        if phase['step']==1:
            assert getattr(f,'checkpoint',None) is None
            return enterprise.Listings([mk_job('0'),mk_job('1'),mk_job('2')],completeness='partial',authoritative_total=5,pages_completed=1,truncated=True,checkpoint={'term':'','next_offset':3})
        assert getattr(f,'checkpoint',None)=={'term':'','next_offset':3}
        # Notice: job '1' is NOT returned in the resumed pagination batch!
        return enterprise.Listings([mk_job('0'),mk_job('3'),mk_job('4')],completeness='complete',authoritative_total=5,pages_completed=2)

    async def fake_enrich(c,job):
        detail_calls.append(job['source_id'])
        if phase['step']==1 and job['source_id']=='1':
            raise ValueError('Detail lookup failed for job 1')
        job['description']=f"Detailed RAG workflow {job['source_id']}"
        job['needs_details']=False
        return job

    monkeypatch.setattr(sources,'fetch_board',fake_fetch)
    monkeypatch.setattr(sources,'enrich_date',fake_enrich)
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py'])
    run(mod.main())

    ckpt1=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'oracle:jpmc' not in ckpt1['completed']
    part1=ckpt1['partial']['oracle:jpmc']
    assert part1['listing_completeness']=='partial'
    assert part1['detail_status']=='partial'
    assert part1['pagination_checkpoint']=={'term':'','next_offset':3}
    assert part1['failed_detail_ids']==['1']
    assert [j['source_id'] for j in part1['pending_jobs']]==['1']
    assert part1['observed']==3
    assert sorted(r['source_id'] for r in db.query('SELECT source_id FROM jobs'))==['0','2']

    phase['step']=2
    detail_calls.clear()
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py','--resume'])
    run(mod.main())

    ckpt2=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'oracle:jpmc' in ckpt2['completed'] and 'oracle:jpmc' not in ckpt2['partial']
    # Job '1' was retried from persisted pending_jobs; already-verified '0' and '2' were skipped.
    assert sorted(detail_calls)==['1','3','4']
    assert sorted(r['source_id'] for r in db.query('SELECT source_id FROM jobs'))==['0','1','2','3','4']
    report2=json.loads((tmp_path/'.local/inventory-report.json').read_text())
    assert report2[0]['listings']==5 and report2[0]['listing_completeness']=='complete' and report2[0]['detail_status']=='resolved'
    health=db.query("SELECT observed_count,crawl_completeness,listing_detail_verified FROM source_health WHERE source_key='oracle:jpmc'")[0]
    assert health['observed_count']==5 and health['crawl_completeness']=='complete' and health['listing_detail_verified']==1


def test_inventory_resume_complete_pagination_with_failed_details(tmp_path,monkeypatch):
    mod,db=_load_index_employers(tmp_path,monkeypatch)
    monkeypatch.setattr(sources,'connected_boards',lambda:[('oracle:jpmc','JPMC')])
    fetch_calls=[]
    fail_id={'id':'1'}
    def mk_job(jid):
        return enterprise.generic_job('oracle:jpmc','JPMC',str(jid),f'AI Role {jid}','India','',f'https://example.com/{jid}',published='2026-11-30T10:00:00Z',needs_details=True)

    async def fake_fetch(c,k,f):
        fetch_calls.append(getattr(f,'checkpoint',None))
        return enterprise.Listings([mk_job('0'),mk_job('1'),mk_job('2')],completeness='complete',authoritative_total=3,pages_completed=1)

    async def fake_enrich(c,job):
        if job['source_id']==fail_id['id']:
            raise httpx.HTTPError('Temporary error')
        job['description']=f"Role details {job['source_id']}"
        job['needs_details']=False
        return job

    monkeypatch.setattr(sources,'fetch_board',fake_fetch)
    monkeypatch.setattr(sources,'enrich_date',fake_enrich)
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py'])
    run(mod.main())

    ckpt1=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'oracle:jpmc' not in ckpt1['completed']
    part1=ckpt1['partial']['oracle:jpmc']
    assert part1['listing_completeness']=='complete'
    assert part1['detail_status']=='partial'
    assert part1['completeness']=='partial'
    assert [j['source_id'] for j in part1['pending_jobs']]==['1']

    fetch_calls.clear();fail_id['id']=None
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py','--resume'])
    run(mod.main())

    assert fetch_calls==[]
    ckpt2=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'oracle:jpmc' in ckpt2['completed'] and 'oracle:jpmc' not in ckpt2['partial']
    assert sorted(r['source_id'] for r in db.query('SELECT source_id FROM jobs'))==['0','1','2']
    report2=json.loads((tmp_path/'.local/inventory-report.json').read_text())
    assert report2[0]['listings']==3


def test_inventory_resume_retains_work_across_repeated_failures_exceptions_and_large_batches(tmp_path,monkeypatch):
    mod,db=_load_index_employers(tmp_path,monkeypatch)
    monkeypatch.setattr(sources,'connected_boards',lambda:[('oracle:jpmc','JPMC')])
    def mk_job(jid):
        return enterprise.generic_job('oracle:jpmc','JPMC',str(jid),f'AI Role {jid}','India','',f'https://example.com/{jid}',published='2026-11-30T10:00:00Z',needs_details=True)

    step={'n':1}
    async def fake_fetch(c,k,f):
        if step['n']==1:
            return enterprise.Listings([mk_job(i) for i in range(520)],completeness='partial',authoritative_total=522,pages_completed=1,truncated=True,checkpoint={'term':'','next_offset':520})
        if step['n']==2:
            raise httpx.ConnectError('Transient outage during resume')
        return enterprise.Listings([mk_job(520),mk_job(521)],completeness='complete',authoritative_total=522,pages_completed=2)

    async def fake_enrich(c,job):
        sid=int(job['source_id'])
        if step['n']==1 and sid>=5:
            raise ValueError('Rate limit batch failure')
        if step['n']==3 and sid==519:
            raise ValueError('Single stubborn failure')
        job['description']=f"Role details {sid}"
        job['needs_details']=False
        return job

    monkeypatch.setattr(sources,'fetch_board',fake_fetch)
    monkeypatch.setattr(sources,'enrich_date',fake_enrich)
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py'])
    run(mod.main())

    ckpt1=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    part1=ckpt1['partial']['oracle:jpmc']
    # >500 pending jobs (515) must all be retained without truncation.
    assert len(part1['pending_jobs'])==515 and len(part1['failed_detail_ids'])==515
    assert part1['observed']==520 and part1['listing_completeness']=='partial'

    # Step 2: fetch_board throws an exception; all prior pending work & checkpoint must survive.
    step['n']=2
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py','--resume'])
    run(mod.main())
    ckpt2=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    part2=ckpt2['partial']['oracle:jpmc']
    assert 'oracle:jpmc' not in ckpt2['completed']
    assert len(part2['pending_jobs'])==515
    assert part2['pagination_checkpoint']=={'term':'','next_offset':520}
    assert part2['listing_completeness']=='partial'
    assert part2['observed']==520

    # Step 3: resume completes pagination, resolves 516 more jobs, but job 519 still fails.
    step['n']=3
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py','--resume'])
    run(mod.main())
    ckpt3=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    part3=ckpt3['partial']['oracle:jpmc']
    assert 'oracle:jpmc' not in ckpt3['completed']
    assert part3['listing_completeness']=='complete'
    assert part3['detail_status']=='partial'
    assert [j['source_id'] for j in part3['pending_jobs']]==['519']
    assert part3['observed']==522

    # Step 4: final resume clears job 519 without re-fetching listings.
    step['n']=4
    monkeypatch.setattr(__import__('sys'),'argv',['index-employers.py','--resume'])
    run(mod.main())
    ckpt4=json.loads((tmp_path/'.local/inventory-checkpoint.json').read_text())
    assert 'oracle:jpmc' in ckpt4['completed'] and 'oracle:jpmc' not in ckpt4['partial']
    assert db.query('SELECT COUNT(*) AS n FROM jobs')[0]['n']==522
