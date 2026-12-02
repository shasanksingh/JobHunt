"""Audit unresolved employers and connect only verified supported public feeds.
Read-only public network checks; blocked or unsupported hosts retain explicit reasons.
"""
import argparse,asyncio,json,re,sys,time
from pathlib import Path
from urllib.parse import urlsplit
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import db,employers,sources,enterprise
ROOT=Path(__file__).resolve().parents[1]


def same_company(left,right):
 a=employers.normal(left);b=employers.normal(right)
 return bool(a and b and (a in b or b in a))


async def main():
 parser=argparse.ArgumentParser();parser.add_argument('--limit',type=int,default=1000);args=parser.parse_args()
 records=json.loads((ROOT/'data/employers.json').read_text(encoding='utf-8'))['employers'];metadata={r['slug']:r for r in records};rows=db.query("SELECT * FROM employer_directory WHERE status IN ('needs_verification','career_url_needed','needs_adapter') ORDER BY name LIMIT ?",(args.limit,));guard=asyncio.Semaphore(6);results=[]
 existing={k.casefold():k for k,n in sources.connected_boards()}
 async with httpx.AsyncClient(timeout=10,follow_redirects=False,headers={'User-Agent':'JobHunt employer-feed verification/1.0'}) as client:
  async def save(row,status,note,key=None,url=None,count=0):
   with db.connection() as c:
    c.execute('UPDATE employer_directory SET status=?,last_checked=?,error=?,source_key=COALESCE(?,source_key),job_count=? WHERE slug=?',(status,time.time(),note,key,count,row['slug']))
    if status=='connected' and key and key.casefold() not in existing:
     c.execute('INSERT INTO employer_connections VALUES(?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET company=excluded.company,career_url=excluded.career_url',(key,row['name'],url,time.time()));existing[key.casefold()]=key
   result={'name':row['name'],'status':status,'reason':note,'source_key':key};results.append(result)
   if status=='connected':print(json.dumps(result),flush=True)
  async def verify(row):
   async with guard:
    meta=metadata.get(row['slug'],{});vendor=meta.get('ats','');host=row['career_host'].lower().strip();slug=meta.get('slug',row['slug']);variants=list(dict.fromkeys([slug,slug.replace('-','')]))
    aliases={'hubspot':'hubspotjobs','pure-storage':'purestorage','khan-academy':'khanacademy','riot-games':'riotgames','epic-games':'epicgames','take-two-interactive':'taketwo','doordash':'doordashusa','veeva-systems':'veeva','mistral-ai':'mistral','airtable':'airtable','palo-alto-networks':'PaloAltoNetworks2','servicenow':'ServiceNow','wns':'WNSGlobalServices','abercrombie':'AbercrombieAndFitchCo','h-m':'HMPersonalityAB','ab-inbev':'ABInBev','nbcuniversal':'NBCUniversal3','accor':'AccorCorpo'}
    if slug in aliases:variants.insert(0,aliases[slug])
    try:
     if vendor=='Greenhouse':
      for candidate in variants:
       if not re.fullmatch('[A-Za-z0-9_-]+',candidate):continue
       r=await client.get(f'https://boards-api.greenhouse.io/v1/boards/{candidate}')
       if r.status_code==429:await save(row,'rate_limited','Public board metadata rate-limited; retry later.');return
       if r.status_code!=200:continue
       data=r.json()
       if not same_company(row['name'],data.get('name','')):continue
       key='greenhouse:'+candidate;r=await client.get(f'https://boards-api.greenhouse.io/v1/boards/{candidate}/jobs',params={'content':'false'});r.raise_for_status();data=r.json()
       if not isinstance(data.get('jobs'),list):continue
       await save(row,'connected','Employer identity and public board response verified.',key,'https://job-boards.greenhouse.io/'+candidate,len(data['jobs']));return
      await save(row,'career_url_needed','The directory name did not resolve to a matching public Greenhouse board. An exact employer board URL is required.');return
     if vendor=='Workday' and re.fullmatch(r'[a-z0-9-]+\.wd\d{1,3}\.myworkdayjobs\.com',host):
      base='https://'+host;r=await client.get(base)
      if r.status_code in [429,403]:await save(row,'rate_limited' if r.status_code==429 else 'access_blocked',f'Official career host returned HTTP {r.status_code}; no alternate path or bypass attempted.');return
      path=''
      if r.is_redirect:
       location=r.headers.get('location','');u=urlsplit(location)
       if location.startswith('/'):path=location
       elif u.scheme=='https' and u.hostname==host:path=u.path
      elif r.status_code==200:
       match=re.search(r'["\'](?:siteId|siteName)["\']\s*:\s*["\']([A-Za-z0-9_-]+)',r.text)
       if match:path='/'+match[1]
      parts=[p for p in path.split('/') if p];site=parts[1] if parts and re.fullmatch('[a-z]{2}-[A-Z]{2}',parts[0]) and len(parts)>1 else parts[0] if parts else ''
      if site and re.fullmatch('[A-Za-z0-9_-]+',site):
       tenant,cluster=host.split('.')[:2];r=await client.post(base+f'/wday/cxs/{tenant}/{site}/jobs',json={'appliedFacets':{},'limit':1,'offset':0,'searchText':''});r.raise_for_status();data=r.json()
       if isinstance(data.get('jobPostings'),list):await save(row,'connected','Official redirect/configuration and public career feed verified.',f'workday:{tenant}:{cluster}:{site}',base+'/'+site,data.get('total',0));return
      await save(row,'career_url_needed','Career host is known, but the exact public Workday career-site path could not be verified.');return
     if vendor in ['Ashby','Lever','SmartRecruiters']:
      # Vendor-wide hosts do not identify a tenant. Use a verified employer URL or source-posting evidence.
      await save(row,'career_url_needed','A complete employer career-board URL is needed; the vendor hostname alone is insufficient.');return
     if not host:await save(row,'career_url_needed','The imported directory contains no employer career URL. Discovery or a submitted official URL is required.');return
     await save(row,'needs_adapter',f'{vendor or "This career platform"} needs a verified adapter or a job-index record; a host alone does not establish live job access.')
    except httpx.HTTPStatusError as error:
     code=error.response.status_code;await save(row,'rate_limited' if code==429 else 'access_blocked' if code==403 else 'unavailable',f'Official public request returned HTTP {code}; no bypass attempted.')
    except (httpx.HTTPError,ValueError,KeyError,TypeError):await save(row,'unavailable','The public verification request timed out or did not return expected career data.')
  await asyncio.gather(*(verify(r) for r in rows))
 report={'checked':len(results),'counts':{},'results':results}
 for r in results:report['counts'][r['status']]=report['counts'].get(r['status'],0)+1
 (ROOT/'.local/employer-verification-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps({'checked':report['checked'],'counts':report['counts']}),flush=True)
if __name__=='__main__':asyncio.run(main())
