import asyncio,json,re,sys
from datetime import datetime,timezone
from pathlib import Path
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import sources
async def main():
 existing=dict(sources.BOARDS);candidate_path=Path('.local/coverage-research/feed-candidates.json');candidates=json.loads(candidate_path.read_text(encoding='utf-8')) if candidate_path.exists() else [(p+':'+r['slug'],r['name']) for r in json.loads(Path('data/employers.json').read_text(encoding='utf-8'))['employers'] if (p:={'Greenhouse':'greenhouse','Ashby':'ashby','Lever':'lever'}.get(r['ats']))];previous=json.loads(Path('data/verified-boards.json').read_text(encoding='utf-8'));results=list(previous);guard=asyncio.Semaphore(6)
 async with httpx.AsyncClient(timeout=15,follow_redirects=False) as c:
  async def probe(key,name):
   if key in existing:return
   provider,slug=key.split(':');assert re.fullmatch('[a-zA-Z0-9_-]+',slug)
   async with guard:
    try:
     url={'greenhouse':f'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=false','ashby':f'https://api.ashbyhq.com/posting-api/job-board/{slug}','lever':f'https://api.lever.co/v0/postings/{slug}?mode=json&limit=1','smartrecruiters':f'https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1'}[provider]
     r=await c.get(url);r.raise_for_status();d=r.json()
     if provider=='smartrecruiters':count=d.get('totalFound',0)
     elif provider in ['greenhouse','ashby']:count=len(d.get('jobs',[]))
     else:count=len(d) if isinstance(d,list) else 0
     if count:results.append({'id':key,'name':name,'verified_at':datetime.now(timezone.utc).isoformat(),'public_jobs_observed':count});print('connected',name,count,flush=True)
    except (httpx.HTTPError,ValueError,TypeError):pass
  await asyncio.gather(*(probe(k,n) for k,n in dict(candidates).items()))
 Path('data/verified-boards.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
 print('New verified connections:',len(results),flush=True)
asyncio.run(main())
