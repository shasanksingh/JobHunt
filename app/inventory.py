"""Shared public vacancy inventory, independent of any user's resume or filters.

Queue continuations retain detail progress. Publication/experience filtering happens
at search time; inventory never broadens a user's confirmed filters.
"""
import asyncio,hashlib,json,time
from datetime import datetime,timezone
import httpx
from . import db,sources,source_cache,employers,service
from .models import Filters


class InventoryFilters(Filters):
    inventory:bool=True
    checkpoint:dict|None=None


async def publish(source=None,*,day=None,offset=0,generation='',checkpoint=None,part=0,failures=0):
    from vercel.queue import send
    from .queue_worker import inventory_requests,InventoryRequest
    day=day or datetime.now(timezone.utc).date().isoformat()
    request=InventoryRequest(source=source,day=day,offset=offset,generation=generation,checkpoint=checkpoint,part=part,failures=failures)
    identity=hashlib.sha256(json.dumps(request.model_dump(),sort_keys=True).encode()).hexdigest()
    await send(inventory_requests,request,idempotency_key='inventory-'+identity)


async def enqueue_daily():
    """Daily cron fans out into bounded per-employer deliveries, not one long HTTP crawl."""
    keys=[k for k,_ in await asyncio.to_thread(sources.connected_boards) if not k.startswith('headcount:')]
    limit=asyncio.Semaphore(4)
    async def enqueue(key):
        async with limit:await publish(key)
    await asyncio.gather(*(enqueue(k) for k in keys))
    await publish()  # Separate delivery for finding and verifying additional employers.
    return len(keys)


async def discover_more():
    from . import discovery
    known={k for k,_ in await asyncio.to_thread(sources.connected_boards)}
    results=[];guard=asyncio.Semaphore(3)
    async with httpx.AsyncClient(timeout=15,follow_redirects=False,headers={'User-Agent':'JobHunt public career discovery/1.0'}) as client:
        found,_=await discovery.discover(client,Filters(roles=['AI Engineer'],locations=['India']))
        async def connect(key):
            async with guard:
                try:
                    report,jobs=await discovery.verify_candidate(client,key)
                    await asyncio.to_thread(discovery.connect_verified,report)
                    await asyncio.to_thread(service.store_jobs,[j for j in jobs if j.get('description') and not j.get('needs_details')],time.time())
                    await publish(key);results.append(key)
                except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError):return
        tasks=[asyncio.create_task(connect(k)) for k in [k for k in found if k not in known][:16]]
        if tasks:
            done,pending=await asyncio.wait(tasks,timeout=190)
            for task in pending:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    return results


def progress_key(source,day):
    return 'inventory-v1:'+db.digest(source+'\n'+day)


def claim_progress(request,owner):
    now=time.time();key=progress_key(request.source,request.day)
    initial={'day':request.day,'owner':owner,'lease_until':now+300,'offset':request.offset,
             'generation':request.generation,'checkpoint':request.checkpoint,'part':request.part,
             'seen':[],'verified':{},'pending':{},'notices':[],'done':False,'listing_failures':0}
    rows=db.query("""INSERT INTO app_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET
        value=json_set(app_meta.value,'$.owner',?,'$.lease_until',?)
        WHERE COALESCE(json_extract(app_meta.value,'$.lease_until'),0)<? RETURNING value""",
        (key,db.encode(initial),owner,now+300,now))
    if not rows:
        from vercel.queue import RetryAfter
        raise RetryAfter(30)
    return json.loads(rows[0]['value'])


def save_progress(request,state,owner):
    state['lease_until']=0
    if not db.execute("UPDATE app_meta SET value=? WHERE key=? AND json_extract(value,'$.owner')=?",
                      (db.encode(state),progress_key(request.source,request.day),owner)):
        raise RuntimeError('Inventory delivery no longer owns its progress lease.')


def fingerprint(job):
    return db.digest(json.dumps([job.get('title'),job.get('updated_at'),job.get('published_at')]))[:24]


def progress_result(key,state,stored=0):
    pending=len(state['pending'])
    listing=state.get('listing_completeness','unknown')
    details='partial' if pending or state.get('remaining',0) else 'complete'
    complete=listing if state.get('done') and not pending and not state.get('remaining',0) else 'partial'
    return {'source':key,'stored':stored,'pending':state.get('remaining',0)+pending,
            'observed':state.get('observed_count',len(state['seen'])),'verified':state.get('verified_count',len(state['verified'])),
            'completeness':complete,'listing_completeness':listing,'detail_completeness':details,
            'detail_failures':sum(item['attempts'] for item in state['pending'].values())}


async def refresh(request):
    if request.source is None:return {'discovered':len(await discover_more())}
    key=request.source;sources.validate_source(key);owner=db.uid()
    state=await asyncio.to_thread(claim_progress,request,owner)
    try:
        if state.get('done'):return progress_result(key,state)
        filters=InventoryFilters(roles=[],locations=[],include_unknown_date=True,checkpoint=state['checkpoint'])
        async with httpx.AsyncClient(timeout=20,follow_redirects=False,headers={'User-Agent':'JobHunt public vacancy inventory/1.0'}) as client:
            try:
                if state.get('listing_finished'):
                    from .enterprise import Listings
                    listing=Listings([],completeness=state.get('listing_completeness','unknown'))
                else:listing=await source_cache.fetch(client,key,filters)
            except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError):
                state['had_errors']=True
                state['listing_failures']+=1;state['part']+=1
                state['notices']=list(dict.fromkeys(state['notices']+['Public listing unavailable; saved detail and pagination progress is retained.']))
                state['done']=state['listing_failures']>=3 or state['part']>=250
                await asyncio.to_thread(save_progress,request,state,owner)
                if not state['done']:await publish(key,day=request.day,part=state['part'])
                return {**progress_result(key,state),'status':'unavailable'}
            state['listing_failures']=0
            jobs=sorted(listing,key=lambda j:(j.get('published_at') or '',j['id']),reverse=True)
            generation=db.digest(json.dumps([(j['id'],j.get('updated_at'),j.get('published_at')) for j in jobs]))[:24]
            offset=state['offset'] if state['generation']==generation else 0
            as_of=getattr(listing,'as_of',time.time())
            cached={r['source_id']:r for r in await asyncio.to_thread(db.query,
                "SELECT source_id,last_seen,json_extract(data,'$.title') title,json_extract(data,'$.updated_at') updated_at,json_extract(data,'$.published_at') published_at FROM jobs WHERE source=?",(key,))}
            seen=set(state['seen']);seen.update(j['id'] for j in jobs);state['seen']=sorted(seen)
            ready=[];details={};pending=state['pending'];versions={}
            for identity,item in pending.items():
                if item['attempts']<3 and len(details)<80:
                    details[identity]=item['job'];versions[identity]=item.get('version') or fingerprint(item['job'])
            end=offset
            while end<len(jobs):
                job=jobs[end];identity=job['id'];version=fingerprint(job)
                prior=cached.get(job['source_id'])
                if state['verified'].get(identity)==version or prior and prior['last_seen']>=as_of and fingerprint(prior)==version:
                    state['verified'][identity]=version;pending.pop(identity,None);end+=1;continue
                if identity in pending and pending[identity]['attempts']>=3:end+=1;continue
                needs=job.get('needs_details') or key.startswith('greenhouse:') and not job.get('published_at')
                if needs:
                    if identity not in details and len(details)>=80:break
                    details[identity]=job;versions[identity]=version
                else:ready.append(job);versions[identity]=version
                end+=1
            guard=asyncio.Semaphore(5)
            async def enrich(identity,job):
                async with guard:
                    try:
                        await asyncio.wait_for(sources.enrich_date(client,job),timeout=10)
                        if job.get('needs_details') or not job.get('description'):raise ValueError('Public job details remain unverified.')
                        ready.append(job)
                    except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError):
                        state['had_errors']=True
                        attempts=pending.get(identity,{}).get('attempts',0)+1
                        job['needs_details']=True
                        pending[identity]={'job':job,'attempts':attempts,'version':versions[identity]}
            await asyncio.gather(*(enrich(identity,j) for identity,j in details.items()))
            for start in range(0,len(ready),100):await asyncio.to_thread(service.store_jobs,ready[start:start+100],as_of)
            for job in ready:
                state['verified'][job['id']]=versions[job['id']];pending.pop(job['id'],None)
            checkpoint=getattr(listing,'checkpoint',None)
            listing_status=getattr(listing,'completeness','unknown')
            # A capped page with a continuation becomes complete only after its last page succeeds.
            if listing_status=='partial' and checkpoint is None:state['listing_problem']=True
            state['listing_completeness']='partial' if checkpoint or state.get('listing_problem') else listing_status
            total=getattr(listing,'authoritative_total',None)
            if total is not None:state['authoritative_total']=total
            state['pub_available']=state.get('pub_available',False) or any(bool(j.get('published_at')) for j in jobs)
            import re
            incoming=list(getattr(listing,'notices',[]))
            if any(re.search(r'failed|unavailable|error|blocked|rate.limit|could not|timed.out',note,re.I) for note in incoming):state['had_errors']=True
            state['notices']=list(dict.fromkeys(state['notices']+incoming))[-15:]
            more_page=end<len(jobs) or checkpoint is not None
            retries=any(item['attempts']<3 for item in pending.values())
            state.update(offset=end if end<len(jobs) else 0,generation=generation if end<len(jobs) else '',
                         checkpoint=state['checkpoint'] if end<len(jobs) else checkpoint,
                         remaining=max(0,len(jobs)-end),part=state['part']+1)
            # A retry-only delivery must not restart already completed listing pages.
            if not more_page:state.update(offset=len(jobs),generation=generation,listing_finished=True)
            continues=(more_page or retries) and state['part']<=250
            state['done']=not continues
            notices=state['notices'][:]
            if pending:notices.append(f'{len(pending)} job details remain unverified; retry state is retained.')
            if (more_page or retries) and not continues:notices.append('Inventory continuation limit reached; saved progress remains incomplete.')
            result=progress_result(key,state,len(ready))
            await asyncio.to_thread(employers.record,key,len(seen),completeness=result['completeness'],
                authoritative_total=state.get('authoritative_total'),pub_available=state['pub_available'],identity_verified=True,
                listing_detail_verified=bool(state['verified']),notices=[f"Listing completeness: {result['listing_completeness']}; detail completeness: {result['detail_completeness']}."]+notices)
            if state['done'] and not more_page and not pending:
                from .job_index import reconcile
                await asyncio.to_thread(reconcile,key,state['seen'],request.day,completeness=result['completeness'],fetch_errors=int(state.get('had_errors',False)))
                state.update(observed_count=len(state['seen']),verified_count=len(state['verified']),seen=[],verified={})
            await asyncio.to_thread(save_progress,request,state,owner)
            if continues:await publish(key,day=request.day,offset=state['offset'],generation=state['generation'],checkpoint=state['checkpoint'],part=state['part'])
            return result
    finally:
        await asyncio.to_thread(db.execute,"UPDATE app_meta SET value=json_set(value,'$.lease_until',0) WHERE key=? AND json_extract(value,'$.owner')=?",(progress_key(key,request.day),owner))
