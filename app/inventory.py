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


async def refresh(request):
    if request.source is None:return {'discovered':len(await discover_more())}
    key=request.source;sources.validate_source(key)
    filters=InventoryFilters(roles=[],locations=[],include_unknown_date=True,checkpoint=request.checkpoint)
    async with httpx.AsyncClient(timeout=20,follow_redirects=False,headers={'User-Agent':'JobHunt public vacancy inventory/1.0'}) as client:
        try:listing=await source_cache.fetch(client,key,filters)
        except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError):return {'source':key,'status':'unavailable'}
        # Refresh newest vacancies first; ID order can bury today's jobs behind years of old postings.
        jobs=sorted(listing,key=lambda j:(j.get('published_at') or '',j['id']),reverse=True)
        generation=hashlib.sha256(json.dumps([(j['id'],j.get('updated_at'),j.get('published_at')) for j in jobs],sort_keys=True).encode()).hexdigest()[:24]
        offset=request.offset if request.generation==generation else 0
        as_of=getattr(listing,'as_of',time.time())
        cached={r['source_id']:r['last_seen'] for r in await asyncio.to_thread(db.query,'SELECT source_id,last_seen FROM jobs WHERE source=?',(key,))}
        ready=[];details=[];end=offset
        while end<len(jobs):
            job=jobs[end]
            if cached.get(job['source_id'],0)>=as_of:end+=1;continue
            needs=job.get('needs_details') or key.startswith('greenhouse:') and not job.get('published_at')
            if needs and len(details)>=80:break
            (details if needs else ready).append(job);end+=1
        failures=request.failures;guard=asyncio.Semaphore(5)
        async def enrich(job):
            nonlocal failures
            async with guard:
                try:
                    await asyncio.wait_for(sources.enrich_date(client,job),timeout=10)
                    if job.get('needs_details') or not job.get('description'):raise ValueError('Public job details remain unverified.')
                    ready.append(job)
                except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError):failures+=1
        await asyncio.gather(*(enrich(j) for j in details))
        for start in range(0,len(ready),100):await asyncio.to_thread(service.store_jobs,ready[start:start+100],as_of)
        checkpoint=getattr(listing,'checkpoint',None)
        continues=end<len(jobs) or checkpoint is not None
        notices=list(getattr(listing,'notices',[]))
        if failures:notices.append('Some public job details could not be verified; they remain excluded until a later refresh succeeds.')
        completeness=getattr(listing,'completeness','unknown')
        if continues or failures:completeness='partial'
        if continues and request.part>=250:
            notices.append('Inventory continuation limit reached; additional source work remains pending.')
        elif continues:
            await publish(key,day=request.day,offset=end if end<len(jobs) else 0,generation=generation if end<len(jobs) else '',checkpoint=request.checkpoint if end<len(jobs) else checkpoint,part=request.part+1,failures=failures)
        await asyncio.to_thread(employers.record,key,len(jobs),completeness=completeness,authoritative_total=getattr(listing,'authoritative_total',None),pub_available=any(bool(j.get('published_at')) for j in jobs),identity_verified=True,listing_detail_verified=bool(ready or cached),notices=notices)
        return {'source':key,'stored':len(ready),'pending':max(0,len(jobs)-end),'completeness':completeness,'detail_failures':failures}
