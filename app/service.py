import asyncio,json,time,sqlite3
from collections import Counter
from datetime import datetime,timezone
import httpx
from . import db,sources,discovery,enterprise,source_cache,search_queue
from .models import Filters
from .alignment import candidate_profile
from .parsing import experience
from .matching import filter_job,rank_job,plausible_title,parse_time,related_role_evidence,evaluate_job,candidate_priority

TASKS={}
SEARCH_SLOTS=asyncio.Semaphore(3)


def store_jobs(jobs,as_of):
    from .matching import parse_time,company_key
    from .parsing import job_experience
    def stamp(value):
        date=parse_time(value)
        return date.timestamp() if date else None
    rows=[]
    for j in jobs:
        if j.get('needs_details') or not j.get('description'):continue
        exp=job_experience(j)
        rows.append((j['id'],j['source'],j['source_id'],db.encode(j),as_of,as_of,
                     j.get('title',''),j.get('company',''),j.get('country_code') or '',j.get('location',''),j.get('workplace',''),
                     ' '.join(j.get('skills',[])),exp.get('min'),exp.get('max'),exp.get('kind','unknown'),
                     j.get('published_at'),stamp(j.get('published_at')),j.get('valid_through'),stamp(j.get('valid_through')),company_key(j.get('company',''))))
    if not rows:return
    columns='id,source,source_id,data,first_seen,last_seen,title,company,country_code,location,workplace,skills,exp_min,exp_max,exp_kind,published_at,published_ts,valid_through,valid_through_ts,company_key'
    updates=','.join(name+'=excluded.'+name for name in columns.split(',')[6:])
    with db.connection() as c:
        c.executemany('INSERT INTO jobs('+columns+') VALUES('+','.join('?' for _ in columns.split(','))+') ON CONFLICT(id) DO UPDATE SET data=excluded.data,last_seen=MAX(jobs.last_seen,excluded.last_seen),is_active=1,missing_streak=0,'+updates,rows)



class SearchStopped(Exception):pass


def _schedule_boards(keys,filters):
    now=time.time()
    snap_by_cache={r['cache_key']:r for r in db.query('SELECT cache_key,source,fetched,expires,retry_at,payload IS NOT NULL AS has_payload FROM source_snapshots')}
    retry_by_source={}
    fetched_by_source={}
    for r in snap_by_cache.values():
        if r['retry_at']>now:retry_by_source[r['source']]=max(retry_by_source.get(r['source'],0),r['retry_at'])
        if r['fetched']:fetched_by_source[r['source']]=max(fetched_by_source.get(r['source'],0),r['fetched'])
    cached_keys=[];deferred_keys=[];by_provider={}
    for key in keys:
        if key in retry_by_source:
            deferred_keys.append((key,'backoff'));continue
        ck=source_cache.key_for(key,filters)
        snap=snap_by_cache.get(ck)
        if snap and snap['has_payload'] and snap['expires']>now:
            cached_keys.append(key)
        else:
            prov=key.split(':',1)[0]
            by_provider.setdefault(prov,[]).append(key)
    regional={}
    if any(p.lower()=='india' for p in filters.locations):
        try:regional={r['source']:r['n'] for r in db.query("SELECT source,count(*) AS n FROM jobs WHERE country_code='IN' AND is_active=1 GROUP BY source")}
        except sqlite3.Error:regional={}
    for prov,items in by_provider.items():
        items.sort(key=lambda k:(-bool(regional.get(k) or 'IN' in sources.MARKETS.get(k,[]) and any(p.lower()=='india' for p in filters.locations)),fetched_by_source.get(k,0)))
    # Round-robin across providers so slow enterprise portals cannot starve fast feeds.
    order=['headcount','greenhouse','ashby','lever','zoho','recruitee','breezy','workable','smartrecruiters','avature','eightfold','oracle','career','phenom','rippling','keka','bofa','amazon','successfactors','talentbrew','workday','icims']
    provs=[p for p in order if p in by_provider]+[p for p in sorted(by_provider) if p not in order]
    live_keys=[];idx=0
    while True:
        added=False
        for p in provs:
            items=by_provider[p]
            if idx<len(items):live_keys.append(items[idx]);added=True
        if not added:break
        idx+=1
    return cached_keys,live_keys,deferred_keys


def selected_sources(filters):
    keys=list(dict.fromkeys(([k for k,n in sources.connected_boards()] if filters.source_scope=='all' else [])+filters.sources))
    if filters.companies:
        from .matching import company_key
        keys=[k for k in keys if k=='headcount:public' or any(company_key(c) in company_key(sources.NAMES.get(k,k.split(':')[1])) for c in filters.companies)]
    return keys


def recent_index(filters,keys,profile=None):
    """Seed agent matches from the same active, strictly filtered public index."""
    if not keys:return []
    from .catalog import candidate_rows
    # A failed refresh must not hide an otherwise eligible active vacancy merely
    # because its last verification is older than 24h. Two complete misses own
    # deactivation; employer publication dates still enforce the selected window.
    return candidate_rows(filters,datetime.now(timezone.utc),
                          extra_where='j.source IN (SELECT value FROM json_each(?))',
                          extra_args=(db.encode(keys),),profile=profile)


def write_matches(agent_id,run_id,rows,lease_owner=None):
    if not rows:return
    with db.connection() as c:
        if not c.execute("SELECT id FROM runs WHERE id=? AND agent_id=? AND status='running'",(run_id,agent_id)).fetchone():raise SearchStopped()
        if lease_owner and not c.execute('SELECT owner FROM search_leases WHERE run_id=? AND owner=? AND expires>?',(run_id,lease_owner,time.time())).fetchone():raise SearchStopped()
        c.executemany('INSERT INTO matches(agent_id,job_id,run_id,score,reasons) VALUES(?,?,?,?,?) ON CONFLICT(agent_id,job_id) DO UPDATE SET run_id=excluded.run_id,score=excluded.score,reasons=excluded.reasons',rows)


def seed_index(agent,run_id):
    """Expose strict index matches before queue startup, without waiting for employer scans."""
    filters=Filters.model_validate(agent['filters']);profile=candidate_profile(agent['profile'],agent.get('resume_text',''))
    matches={}
    for row in recent_index(filters,selected_sources(filters),profile=profile):
        job=json.loads(row['data'])
        if job.get('needs_details') or not job.get('description'):continue
        result,_=evaluate_job(job,filters,profile)
        if result:
            score,why=result
            matches[job['apply_url']]=(agent['id'],job['id'],run_id,score,db.encode(why))
    write_matches(agent['id'],run_id,list(matches.values()))
    return len(matches)


async def search(agent,run_id,lease_owner=None):
    filters=Filters.model_validate(agent['filters']);profile=candidate_profile(agent['profile'],agent.get('resume_text',''));matched={};rejections={};rejected=Counter()
    keys=selected_sources(filters)
    summary={'stage':'queued','boards_done':0,'boards_total':len(keys),'attempted':0,'completed':0,'partial':0,'unknown':0,'deferred':0,'unavailable':0,'fetched':0,'shortlisted':0,'matched':0,'date_unknown':0,'cached_boards':0,'live_boards':0,'errors':[],'sources':[],'activity':[],'excluded':{},'coverage':'Connected public employer feeds and indexed-board discovery. Coverage is bounded; blocked, private and unindexed listings can be missing.'}
    last_check=0.0;last_progress=0.0;persisted={};persist_lock=asyncio.Lock()
    async def ensure_active(force=False):
        nonlocal last_check
        if not force and time.monotonic()-last_check<1:return
        if lease_owner:
            active=await asyncio.to_thread(search_queue.active,run_id,lease_owner)
        else:active=await asyncio.to_thread(db.query,"SELECT id FROM runs WHERE id=? AND status='running'",(run_id,))
        if not active:raise SearchStopped()
        last_check=time.monotonic()
    async def finish(status):
        await ensure_active(force=True)
        sql="UPDATE runs SET status=?,summary=?,finished=? WHERE id=? AND status='running'"
        args=(status,db.encode(summary),time.time(),run_id)
        if lease_owner:
            sql+=' AND EXISTS(SELECT 1 FROM search_leases WHERE run_id=runs.id AND owner=? AND expires>?)'
            args+= (lease_owner,time.time())
        await asyncio.to_thread(db.execute,sql,args)
    def reject(job,reason):
        rejections[job['id']]=reason
    async def progress(text=None,force=False):
        nonlocal last_progress
        if text:summary['activity']=(summary['activity']+[{'text':text}])[-100:]
        summary['matched']=len(matched);summary['excluded']=dict(Counter(rejections.values()))
        if not force and time.monotonic()-last_progress<1:return
        last_progress=time.monotonic()
        await ensure_active()
        if lease_owner:
            if not await asyncio.to_thread(db.execute,'UPDATE search_leases SET expires=? WHERE run_id=? AND owner=? AND expires>?',(time.time()+search_queue.LEASE_SECONDS,run_id,lease_owner,time.time())):raise SearchStopped()
        await asyncio.to_thread(db.execute,"UPDATE runs SET summary=? WHERE id=? AND status='running'",(db.encode(summary),run_id))
    def accept(job):
        if job.get('description'):job['experience']=experience(job['description'])
        result,why=evaluate_job(job,filters,profile)
        if result is None:reject(job,why[0]);return False
        score,explanation=result
        rejections.pop(job['id'],None)
        matched[job['apply_url']]=(job,score,explanation)
        return True
    async def persist():
        # Only changed matches are written; cancellation and worker ownership remain transactionally fenced.
        async with persist_lock:
            changed={job['id']:(score,db.encode(why)) for job,score,why in matched.values() if persisted.get(job['id'])!=(score,db.encode(why))}
            rows=[(agent['id'],identity,run_id,score,why) for identity,(score,why) in changed.items()]
            if rows:
                await asyncio.to_thread(write_matches,agent['id'],run_id,rows,lease_owner)
                persisted.update(changed)

    try:
        async with SEARCH_SLOTS:
            search_started=time.monotonic()
            await progress('Searching the recent employer index with your exact date, location and experience filters.')
            try:indexed=await asyncio.to_thread(recent_index,filters,keys)
            except sqlite3.Error:
                indexed=[]
                summary['errors'].append({'source':'index','message':'Recent index lookup timed out; checking employer feeds directly.'})
            detail_cache={}
            for index,row in enumerate(indexed):
                job=json.loads(row['data'])
                detail_cache[job['id']]=row
                if job['source'] in keys and not job.get('needs_details'):accept(job)
                if matched and index%100==0:await persist();await progress();await asyncio.sleep(0)
            if matched:await persist();await progress(f'{len(matched)} matches from recently verified employer data are available while refresh continues.')
            cached_keys,live_keys,deferred_keys=await asyncio.to_thread(_schedule_boards,keys,filters)
            try:detail_blocked={r['job_id'] for r in await asyncio.to_thread(db.query,'SELECT job_id FROM detail_backoff WHERE retry_at>?',(time.time(),))}
            except sqlite3.Error:detail_blocked=set()
            for dk,reason in deferred_keys:
                name=sources.NAMES.get(dk,dk.split(':')[1] if ':' in dk else dk)
                summary['deferred']+=1;summary['boards_done']+=1
                summary['sources'].append({'source':dk,'name':name,'status':'deferred','reason':reason,'completeness':'unknown','fetched':0})
            board_limit=asyncio.Semaphore(12);detail_limit=asyncio.Semaphore(10);seen=set(keys)
            provider_limits={'workday':asyncio.Semaphore(3),'oracle':asyncio.Semaphore(4),'eightfold':asyncio.Semaphore(4),'icims':asyncio.Semaphore(2)}
            default_provider_limit=asyncio.Semaphore(6)
            async with httpx.AsyncClient(timeout=httpx.Timeout(12,connect=5),follow_redirects=False,limits=httpx.Limits(max_connections=24,max_keepalive_connections=16),headers={'User-Agent':'JobHunt/0.3 (public employer job search)','Accept':'application/json'}) as client:
                async def board(key):
                    prov=key.split(':',1)[0]
                    prov_sem=provider_limits.get(prov,default_provider_limit)
                    async with prov_sem,board_limit:
                        await ensure_active()
                        summary['attempted']+=1
                        name=sources.NAMES.get(key,key.split(':')[1]);pending={}
                        async def process():
                            jobs=await source_cache.fetch(client,key,filters)
                            cached=getattr(jobs,'cached',False);as_of=getattr(jobs,'as_of',time.time())
                            comp=getattr(jobs,'completeness','unknown')
                            auth_total=getattr(jobs,'authoritative_total',None)
                            summary['cached_boards' if cached else 'live_boards']+=1;summary['fetched']+=len(jobs)
                            for note in getattr(jobs,'notices',[]):summary['errors'].append({'source':key,'message':note})
                            candidates=[];ready=[]
                            for job in jobs:
                                if job.get('needs_details') and job.get('title') and not plausible_title(job,filters.roles):reject(job,'Role does not match the selected titles.');continue
                                # Dates already supplied by employers can reject old rows before expensive detail requests.
                                pre=filters.model_copy(deep=True)
                                if job.get('needs_details'):
                                    pre.roles=[];pre.locations=[];pre.workplace='any';pre.required_skills=[];pre.compatible_only=False;pre.include_unknown_experience=True
                                if filters.include_related and related_role_evidence(job,filters.roles):pre.roles=[]
                                pre.include_unknown_date=True
                                accepted,why=filter_job(job,pre,profile,skip_date=not bool(job.get('published_at')))
                                if not accepted:reject(job,why[0]);continue
                                if job.get('needs_details') or job['source'].startswith('greenhouse:') and not job.get('published_at'):
                                    if not source_cache.details(job,detail_cache):
                                        if job['id'] in detail_blocked:reject(job,'Details temporarily unverified; retry deferred.');continue
                                        candidates.append(job);continue
                                if accept(job):ready.append(job)
                            await asyncio.to_thread(store_jobs,ready,as_of)
                            await persist();await progress(f'{name}: {len(jobs)} listings read'+(' from fresh cache.' if cached else ' from the employer.'))
                            summary['shortlisted']+=len(candidates)
                            budget=100;detail_failures=0
                            if len(candidates)>budget:
                                comp='partial'
                                summary['errors'].append({'source':key,'message':f'{len(candidates)} candidates need details; {budget} checked in this pass. Narrow filters for complete verification.'})
                            # Prioritise identifiable role titles and newest source dates, never search-index dates.
                            candidates.sort(key=candidate_priority,reverse=True)
                            pending.update({j['id']:j for j in candidates[:budget]})
                            async def detail(job):
                                nonlocal detail_failures
                                async with detail_limit:
                                    try:
                                        await asyncio.wait_for(sources.enrich_date(client,job),timeout=10)
                                        if job.get('needs_details'):detail_failures+=1;reject(job,'Job details could not be verified.');return
                                        await asyncio.to_thread(store_jobs,[job],time.time());detail_cache[job['id']]={'data':db.encode(job),'last_seen':time.time()};accept(job);pending.pop(job['id'],None)
                                        if len(matched)%5==0:await persist();await progress()
                                    except asyncio.CancelledError:raise
                                    except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError):
                                        detail_failures+=1;await asyncio.to_thread(source_cache.defer,job);pending.pop(job['id'],None);reject(job,'Job details could not be verified.')
                            await asyncio.gather(*(detail(j) for j in candidates[:budget]))
                            if detail_failures and comp=='complete':comp='partial'
                            await persist()
                            summary[{'complete':'completed','partial':'partial'}.get(comp,'unknown')]+=1
                            summary['sources'].append({'source':key,'name':name,'status':'ok','completeness':comp,'authoritative_total':auth_total,'fetched':len(jobs),'cached':cached,'as_of':as_of})
                        try:
                            await asyncio.wait_for(process(),timeout=40)
                        except asyncio.CancelledError:raise
                        except (httpx.HTTPError,ValueError,KeyError,TypeError,TimeoutError) as error:
                            for job in pending.values():await asyncio.to_thread(source_cache.defer,job,60)
                            cat,code=source_cache.categorize_error(error)
                            msg=f'Employer source returned HTTP {code}; retry backoff applies.' if code else str(error)[:240] if isinstance(error,ValueError) else 'Employer source timed out or could not be read. Other sources continue.'
                            summary['unavailable']+=1
                            summary['errors'].append({'source':key,'message':msg});summary['sources'].append({'source':key,'name':name,'status':'unavailable','failure_category':cat,'completeness':'unknown','fetched':0})
                        finally:
                            summary['boards_done']+=1;await persist();await progress()
                async def discover_more():
                    if not filters.discover_companies:return
                    try:
                        extra,notices=await asyncio.wait_for(discovery.discover(client,filters),timeout=12)
                        new=[k for k in extra if k not in seen];seen.update(new)
                        if filters.companies:
                            from .matching import company_key
                            new=[k for k in new if any(company_key(c) in company_key(sources.NAMES.get(k,k.split(':')[1])) for c in filters.companies)]
                        summary['discovered_boards']=len(new);summary['boards_total']+=len(new)
                        for n in notices:summary['errors'].append({'source':'discovery','message':n})
                        await asyncio.gather(*(board(k) for k in new))
                    except asyncio.CancelledError:raise
                    except (TimeoutError,httpx.HTTPError):summary['errors'].append({'source':'discovery','message':'Discovery timed out; employer scans continued independently.'})
                summary['stage']='fetching';await progress(f'Checking {len(keys)} employer feeds concurrently. Cached boards are reused for 10 minutes.')
                fast_providers={'greenhouse','ashby','lever','keka','amazon','headcount','zoho','recruitee','breezy','workable'}
                fast_queue=asyncio.Queue();slow_queue=asyncio.Queue()
                for k in cached_keys+live_keys:
                    (fast_queue if (k.split(':',1)[0] in fast_providers or k=='career:infosys') else slow_queue).put_nowait(k)
                async def worker(q):
                    while not q.empty():
                        try:k=q.get_nowait()
                        except asyncio.QueueEmpty:break
                        if time.monotonic()-search_started>=78:
                            name=sources.NAMES.get(k,k.split(':')[1] if ':' in k else k)
                            summary['deferred']+=1;summary['boards_done']+=1
                            summary['sources'].append({'source':k,'name':name,'status':'deferred','reason':'budget','completeness':'unknown','fetched':0})
                            continue
                        try:await board(k)
                        except SearchStopped:raise
                        except (sqlite3.Error,ValueError,KeyError,TypeError) as error:
                            summary['errors'].append({'source':k,'message':'Source processing was interrupted; other feeds continue.','failure_category':type(error).__name__})
                workers=[worker(fast_queue) for _ in range(min(6,fast_queue.qsize()))]+[worker(slow_queue) for _ in range(min(8,slow_queue.qsize()))]
                try:
                    results=await asyncio.wait_for(asyncio.gather(*workers,discover_more(),return_exceptions=True),timeout=92)
                    if any(isinstance(r,SearchStopped) for r in results):raise SearchStopped()
                    for result in results:
                        if isinstance(result,Exception):summary['errors'].append({'source':'search','message':'A worker stopped early; other feeds continued.','failure_category':type(result).__name__})
                except TimeoutError:
                    for q in (fast_queue,slow_queue):
                        while not q.empty():
                            try:k=q.get_nowait()
                            except asyncio.QueueEmpty:break
                            name=sources.NAMES.get(k,k.split(':')[1] if ':' in k else k)
                            summary['deferred']+=1;summary['boards_done']+=1
                            summary['sources'].append({'source':k,'name':name,'status':'deferred','reason':'budget','completeness':'unknown','fetched':0})
                    summary['errors'].append({'source':'search','message':'Some slower employer feeds were deferred under the search budget; verified results are retained.'})
            status='complete' if matched or any(s['status']=='ok' for s in summary['sources']) else 'failed'
            summary['stage']='complete' if status=='complete' else 'failed';await persist();await progress(f'Finished: {len(matched)} verified matches. Location, dates and experience filters were kept; related AI/ML roles are labelled separately.')
            await progress(force=True)
            await finish(status)
    except SearchStopped:
        return
    except asyncio.CancelledError:
        if lease_owner:raise
        summary['stage']='cancelled'
        db.execute("UPDATE runs SET status='cancelled',summary=?,finished=? WHERE id=? AND status='running'",(db.encode(summary),time.time(),run_id));raise
    except Exception as error:
        summary['failure_category']=type(error).__name__
        summary['stage']='complete' if matched else 'failed';summary['errors'].append({'source':'search','message':'Refresh reached its time budget. Verified partial matches are retained; coverage is incomplete.'});await persist();await progress()
        await finish('complete' if matched else 'failed')
    finally:
        if not lease_owner:TASKS.pop(agent['id'],None)


def launch(agent,run_id):TASKS[agent['id']]=asyncio.create_task(search(agent,run_id))

def cancel(agent_id):
    db.execute("UPDATE runs SET status='cancelled',finished=?,summary=? WHERE agent_id=? AND status='running'",(time.time(),db.encode({'stage':'cancelled','activity':[{'text':'Search stopped. Verified results remain available.'}]}),agent_id))
    task=TASKS.get(agent_id)
    if task:task.get_loop().call_soon_threadsafe(task.cancel)
