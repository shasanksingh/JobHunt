"""Maintenance inventory: all public postings from connected feeds, outside interactive-search caps.
Unconfigured/private/blocked employers remain explicit failures; atomic run-scoped resume.
"""
import argparse,asyncio,json,sys,time,uuid
from datetime import datetime,timezone
from pathlib import Path
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import sources,service,employers,source_cache
from app.models import Filters


class InventoryFilters(Filters):
 inventory:bool=True
 checkpoint:dict|None=None


def _job_key(job):
 return str(job.get('id') or job.get('source_id') or job.get('apply_url') or '')


def _detail_id(job):
 return str(job.get('source_id') or job.get('id') or '')


def _combine_completeness(listing_comp,has_failures):
 if listing_comp=='complete':return 'partial' if has_failures else 'complete'
 return listing_comp or 'unknown'


def _partial_state(listing_comp,detail_status,pag_ckpt,remaining,verified_ids,seen_ids,auth_total,pub_avail,notices,failure_category=None):
 unresolved=list(remaining.values())
 entry={
  'completeness':_combine_completeness(listing_comp,bool(unresolved)),
  'listing_completeness':listing_comp,
  'detail_status':detail_status,
  'pagination_checkpoint':pag_ckpt,
  'failed_detail_ids':[_detail_id(j) for j in unresolved],
  'pending_jobs':unresolved,
  'verified_ids':sorted(verified_ids),
  'seen_ids':sorted(seen_ids),
  'observed':len(seen_ids),
  'authoritative_total':auth_total,
  'publication_date_available':pub_avail,
  'notices':list(notices),
 }
 if failure_category is not None:entry['failure_category']=failure_category
 return entry


async def main():
 parser=argparse.ArgumentParser()
 parser.add_argument('--company')
 parser.add_argument('--concurrency',type=int,default=3)
 parser.add_argument('--resume',action='store_true')
 args=parser.parse_args()
 # Server must be idle for schema initialization; this tool doesn't initialize or interrupt search runs.
 ckpt_path=Path('.local/inventory-checkpoint.json')
 state={'run_id':uuid.uuid4().hex,'started_at':datetime.now(timezone.utc).isoformat(),'completed':[],'partial':{}}
 if args.resume and ckpt_path.exists():
  loaded=json.loads(ckpt_path.read_text(encoding='utf-8'))
  state['run_id']=loaded.get('run_id',state['run_id'])
  state['started_at']=loaded.get('started_at',state['started_at'])
  state['completed']=list(loaded.get('completed',[]))
  state['partial']=dict(loaded.get('partial',{}))
 completed=set(state['completed'])
 ckpt_lock=asyncio.Lock()

 async def save_checkpoint():
  async with ckpt_lock:
   ckpt_path.parent.mkdir(parents=True,exist_ok=True)
   state['completed']=sorted(completed)
   tmp=ckpt_path.with_suffix('.tmp')
   tmp.write_text(json.dumps(state,indent=2)+'\n',encoding='utf-8')
   tmp.replace(ckpt_path)

 base_filters=InventoryFilters(roles=[],locations=[],include_unknown_date=True)
 guard=asyncio.Semaphore(max(1,min(5,args.concurrency)))
 stats=[]
 async with httpx.AsyncClient(timeout=20,follow_redirects=False) as client:
  async def board(key,name):
   if args.resume and key in completed:return
   async with guard:
    prev=dict(state['partial'].get(key,{})) if args.resume else {}
    prev_pag_ckpt=prev.get('pagination_checkpoint')
    prev_listing_comp=prev.get('listing_completeness')
    if not prev_listing_comp:
     prev_listing_comp='partial' if prev_pag_ckpt is not None else prev.get('completeness','unknown')
    pending_map={}
    for pj in prev.get('pending_jobs',[]):
     pk=_job_key(pj)
     if pk:pending_map[pk]=dict(pj)
    verified_ids=set(str(x) for x in prev.get('verified_ids',[]))
    seen_ids=set(str(x) for x in prev.get('seen_ids',[]))|set(pending_map.keys())|verified_ids
    auth_total=prev.get('authoritative_total')
    notices=list(prev.get('notices',[]))
    pub_any=bool(prev.get('publication_date_available'))
    saw_pub_known=prev.get('publication_date_available') is not None

    listing_comp=prev_listing_comp
    pag_ckpt=prev_pag_ckpt
    remaining=dict(pending_map)
    try:
     if prev_listing_comp=='complete' and prev_pag_ckpt is None and pending_map:
      fetched=[]
     else:
      f=base_filters.model_copy(update={'checkpoint':prev_pag_ckpt})
      fetched=await asyncio.wait_for(sources.fetch_board(client,key,f),timeout=900)
      listing_comp=getattr(fetched,'completeness','unknown')
      pag_ckpt=getattr(fetched,'checkpoint',None)
      fetched_total=getattr(fetched,'authoritative_total',None)
      if fetched_total is not None:auth_total=fetched_total
      for note in getattr(fetched,'notices',[]):
       if note not in notices:notices.append(note)

     work_by_key=dict(pending_map)
     for job in fetched:
      k=_job_key(job)
      if not k:continue
      seen_ids.add(k)
      saw_pub_known=True
      if job.get('published_at'):pub_any=True
      if k in verified_ids:continue
      existing=work_by_key.get(k)
      if existing is None or (existing.get('needs_details') and not job.get('needs_details')):
       work_by_key[k]=dict(job)

     remaining=dict(work_by_key)
     verified_batch=[]

     def flush_verified():
      nonlocal verified_batch
      if not verified_batch:return
      service.store_jobs(verified_batch,time.time())
      for item in verified_batch:
       ik=_job_key(item)
       verified_ids.add(ik)
       remaining.pop(ik,None)
      verified_batch=[]

     for job in work_by_key.values():
      try:
       if job.get('needs_details') or not job.get('published_at'):await sources.enrich_date(client,job)
       if job.get('needs_details'):continue
       saw_pub_known=True
       if job.get('published_at'):pub_any=True
       verified_batch.append(job)
       if len(verified_batch)>=50:flush_verified()
      except (httpx.HTTPError,ValueError,KeyError,TimeoutError):
       pass
     flush_verified()

     unresolved=list(remaining.values())
     failures=len(unresolved)
     failed_ids=[_detail_id(j) for j in unresolved]
     detail_status='resolved' if failures==0 else 'partial'
     overall_comp=_combine_completeness(listing_comp,failures>0)
     record_notices=list(notices)
     if failures and 'Some job details remain unverified.' not in record_notices:
      record_notices.append('Some job details remain unverified.')
     cumulative_observed=len(seen_ids)
     pub_avail=pub_any if (saw_pub_known or seen_ids) else None

     employers.record(
      key,
      cumulative_observed,
      completeness=overall_comp,
      authoritative_total=auth_total,
      pub_available=pub_avail,
      identity_verified=True,
      listing_detail_verified=bool(verified_ids),
      notices=record_notices,
     )
     if listing_comp=='complete' and failures==0:
      completed.add(key)
      state['partial'].pop(key,None)
     else:
      state['partial'][key]=_partial_state(listing_comp,detail_status,pag_ckpt,remaining,verified_ids,seen_ids,auth_total,pub_avail,notices)
     await save_checkpoint()
     stats.append({
      'source':key,
      'company':name,
      'listings':cumulative_observed,
      'batch_listings':len(fetched),
      'verified':len(verified_ids),
      'authoritative_total':auth_total,
      'completeness':overall_comp,
      'listing_completeness':listing_comp,
      'detail_status':detail_status,
      'detail_failures':failures,
      'failed_detail_ids':failed_ids,
      'notices':record_notices,
     })
    except (Exception,asyncio.CancelledError) as e:
     failures=len(remaining)
     pub_avail=pub_any if (saw_pub_known or seen_ids) else None
     cat,code=source_cache.categorize_error(e) if isinstance(e,Exception) else ('cancelled',None)
     detail_status='partial' if failures else prev.get('detail_status','unknown')
     employers.record(key,error='Public feed unavailable or maintenance time budget reached.',code=code,failure_category=cat)
     state['partial'][key]=_partial_state(listing_comp,detail_status,pag_ckpt,remaining,verified_ids,seen_ids,auth_total,pub_avail,notices,failure_category=cat)
     await save_checkpoint()
     stats.append({'source':key,'company':name,'error':type(e).__name__,'failure_category':cat,'http_status':code,'listings':len(seen_ids),'listing_completeness':listing_comp,'pending_count':failures})
     if isinstance(e,asyncio.CancelledError):raise
    print(json.dumps(stats[-1]),flush=True)

  await asyncio.gather(*(board(k,n) for k,n in sources.connected_boards() if not args.company or args.company.lower() in n.lower()))
 Path('.local/inventory-report.json').write_text(json.dumps(stats,indent=2),encoding='utf-8')


if __name__=='__main__':asyncio.run(main())
