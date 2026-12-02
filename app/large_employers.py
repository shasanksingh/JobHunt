"""Allowlisted public employer APIs; publication dates come from employer records."""
import asyncio,contextvars,json,re,time
from datetime import datetime,timezone
from urllib.parse import quote
import httpx
from . import enterprise,public_sources

_VARIANT_CTX=contextvars.ContextVar('jobhunt_variant_ctx',default=None)

def variant_deadline():
 ctx=_VARIANT_CTX.get()
 return ctx.get('deadline') if ctx else None

def record_variant_progress(jobs):
 ctx=_VARIANT_CTX.get()
 if not ctx:return
 for j in jobs:ctx['jobs'][j['id']]=j

ORACLE={
 'oracle:exl':('EXL','https://fa-ewjt-saasfaprod1.fa.ocs.oraclecloud.com','CX_2','https://fa-ewjt-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2'),
 'oracle:jpmc':('JPMorgan Chase','https://jpmc.fa.oraclecloud.com','CX_1001','https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001'),
 'oracle:oracle':('Oracle','https://eeho.fa.us2.oraclecloud.com','jobsearch','https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/jobsearch'),
 'oracle:amex':('American Express','https://egug.fa.us2.oraclecloud.com','CX_1','https://careers.americanexpress.com/en/sites/CX_1'),
 'oracle:infosys-bpo':('Infosys BPO','https://ejov.fa.em2.oraclecloud.com','CX_1','https://ejov.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:wipro-oci':('Wipro','https://fa-evmm-saasfaprod1.fa.ocs.oraclecloud.com','CX_1001','https://fa-evmm-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001'),
 'oracle:cognizant':('Cognizant','https://fa-eqbj-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-eqbj-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:lti':('LTIMindtree','https://fa-ewng-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-ewng-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:deloitte':('Deloitte','https://egsx.fa.us2.oraclecloud.com','CX_1003','https://egsx.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1003'),
 'oracle:tata-comm':('Tata Communications','https://fa-ewky-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-ewky-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:genpact':('Genpact','https://fa-esbh-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-esbh-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:kpmg':('KPMG','https://fa-evge-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-evge-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:akamai':('Akamai','https://fa-extu-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-extu-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:fortinet':('Fortinet','https://edel.fa.us2.oraclecloud.com','CX_2001','https://edel.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2001'),
 'oracle:honeywell':('Honeywell','https://ibqbjb.fa.ocs.oraclecloud.com','CX_1','https://ibqbjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:emerson':('Emerson','https://hdjq.fa.us2.oraclecloud.com','CX_1','https://hdjq.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:ti':('Texas Instruments','https://edbz.fa.us2.oraclecloud.com','CX_1','https://edbz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:digitalrealty':('Digital Realty','https://hdep.fa.us2.oraclecloud.com','CX_1','https://hdep.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:lazard':('Lazard','https://icbpjb.fa.ocs.oraclecloud.com','CX_1','https://icbpjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:cummins':('Cummins','https://fa-espx-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-espx-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:firstsolar':('First Solar','https://fa-esbv-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-esbv-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:ihg':('IHG','https://fa-evax-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-evax-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:mayoclinic':('Mayo Clinic','https://fa-euwp-saasfaprod1.fa.ocs.oraclecloud.com','CX_1','https://fa-euwp-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:tenet':('Tenet Healthcare','https://eodr.fa.us2.oraclecloud.com','CX_1','https://eodr.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:molina':('Molina Healthcare','https://hckd.fa.us2.oraclecloud.com','CX_1','https://hckd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:ucsfhealth':('UCSF Health','https://iazuqy.fa.ocs.oraclecloud.com','CX_1','https://iazuqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:macys':("Macy's",'https://ebwh.fa.us2.oraclecloud.com','CX_1','https://ebwh.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:kroger':('Kroger','https://eluq.fa.us2.oraclecloud.com','CX_2001','https://eluq.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2001'),
 'oracle:albertsons':('Albertsons','https://eofd.fa.us6.oraclecloud.com','CX_1','https://eofd.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:aeo':('American Eagle','https://hcml.fa.us2.oraclecloud.com','AEO-Careers','https://hcml.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/AEO-Careers'),
 'oracle:subaru':('Subaru','https://hcal.fa.us2.oraclecloud.com','CX_1','https://hcal.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:yum':('Yum! Brands','https://eczd.fa.us2.oraclecloud.com','CX_1','https://eczd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:coldwellbanker':('Coldwell Banker','https://ibmqjb.fa.ocs.oraclecloud.com','CX_1','https://ibmqjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:internationalpaper':('International Paper','https://iazbqy.fa.ocs.oraclecloud.com','CX_1','https://iazbqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
 'oracle:csx':('CSX','https://fa-eowa-saasfaprod1.fa.ocs.oraclecloud.com','CSXCareers','https://fa-eowa-saasfaprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CSXCareers'),
 'oracle:sherwinwilliams':('Sherwin-Williams','https://ejhp.fa.us6.oraclecloud.com','CX_1','https://ejhp.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1'),
}
BOARDS=[(k,v[0]) for k,v in ORACLE.items()]+[('amazon:jobs','Amazon'),('workday:pwc:wd3:Global_Experienced_Careers','PwC')]


def workplace(value):
 value=(value or '').lower()
 return 'remote' if 'remote' in value else 'hybrid' if 'hybrid' in value else 'onsite' if 'site' in value else 'unspecified'


async def _paged_collect(name,total,first_rows,step,cap,fetch_page,parse_rows,make_job,inventory,term,start_offset=None):
 jobs={};seen_ids=set();notices=[];pages_completed=1;truncated=False;checkpoint=None;parser_dropped=0;premature_empty=False;shortfall=False
 def ingest(rows):
  nonlocal parser_dropped
  added=[]
  for item in rows:
   try:job=make_job(item)
   except (ValueError,KeyError,TypeError):
    if item:parser_dropped+=1
    continue
   if not job:
    if item:parser_dropped+=1
    continue
   jobs[job['id']]=job;added.append(job)
  return added
 first_added=ingest(first_rows);seen_ids.update(j['id'] for j in first_added);record_variant_progress(first_added)
 if total is not None and cap<total:
  truncated=True;notices.append(f'{name}: newest {cap} matching openings loaded; additional older results may exist.')
 repeated=False
 first_off=max(step,int(start_offset)) if start_offset and step>0 else step
 if first_rows and step>0 and (total is None or first_off<cap):
  offsets=list(range(first_off,cap,step));deadline=variant_deadline()
  if deadline is None and not inventory:deadline=time.monotonic()+20
  for idx in range(0,len(offsets),3):
   batch=offsets[idx:idx+3]
   if not inventory and deadline is not None and time.monotonic()>=deadline:
    truncated=True;checkpoint={'term':term,'next_offset':batch[0]};notices.append(f'{name}: source budget reached after {pages_completed} pages; earlier results retained.');break
   async def one(off):
    coro=fetch_page(off)
    if inventory or deadline is None:return await coro
    rem=max(2.0,deadline-time.monotonic())
    return await asyncio.wait_for(coro,timeout=rem)
   results=await asyncio.gather(*(one(off) for off in batch),return_exceptions=True)
   for res in results:
    if isinstance(res,asyncio.CancelledError):raise res
   for off,res in zip(batch,results):
    if isinstance(res,BaseException):
     truncated=True;checkpoint=checkpoint or {'term':term,'next_offset':off}
     notices.append(f'{name}: some additional pages were unavailable; earlier results retained.');continue
    rows=parse_rows(res)
    if not rows:
     premature_empty=True;truncated=True;checkpoint=checkpoint or {'term':term,'next_offset':off}
     notices.append(f'{name}: employer pagination ended early at offset {off}; coverage is incomplete.');break
    page_jobs=ingest(rows)
    page_ids=[j['id'] for j in page_jobs]
    if page_ids and all(pid in seen_ids for pid in page_ids):
     truncated=True;repeated=True;checkpoint=checkpoint or {'term':term,'next_offset':off}
     notices.append(f'{name}: employer pagination repeated; coverage is incomplete.');break
    seen_ids.update(page_ids);pages_completed+=1;record_variant_progress(page_jobs)
   if repeated or premature_empty:break
 if parser_dropped:
  truncated=True;notices.append(f'{name}: {parser_dropped} listing(s) could not be normalized; coverage may be incomplete.')
 if total is not None and len(jobs)<min(total,cap) and not start_offset and not repeated and not premature_empty:
  shortfall=True;truncated=True;checkpoint=checkpoint or {'term':term,'next_offset':step*pages_completed}
  notices.append(f'{name}: loaded {len(jobs)} of {total} reported listings; coverage is incomplete.')
 comp='partial' if (truncated or notices or premature_empty or shortfall or parser_dropped) else 'complete'
 return enterprise.Listings(jobs.values(),notices,completeness=comp,authoritative_total=total,pages_completed=pages_completed,truncated=truncated or comp=='partial',checkpoint=checkpoint)


async def _oracle_query(client,key,filters,term):
 name,base,site,web=ORACLE[key];term=re.sub('[,;]',' ',term);inventory=bool(getattr(filters,'inventory',False))
 ckpt=getattr(filters,'checkpoint',None) if inventory else None
 start_off=ckpt.get('next_offset') if isinstance(ckpt,dict) and ckpt.get('term',term)==term else None
 async def fetch_page(off):
  finder=f'findReqs;siteNumber={site},keyword={term},limit=50,offset={off},sortBy=POSTING_DATES_DESC'
  if public_sources.india_scope(filters):finder+=',location=India'
  r=await client.get(base+'/hcmRestApi/resources/latest/recruitingCEJobRequisitions',params={'onlyData':'true','expand':'requisitionList','finder':finder});r.raise_for_status()
  items=r.json().get('items',[])
  return items[0] if items else {}
 def make_job(item):
  identity=str(item['Id'])
  if not re.fullmatch('[A-Za-z0-9_-]+',identity):return None
  # List dates have day precision; details recover the exact publication time.
  return enterprise.generic_job(key,name,identity,item.get('Title',''),item.get('PrimaryLocation',''),'',web+'/job/'+quote(identity),workplace=workplace(item.get('WorkplaceType')),needs_details=True,country_code=item.get('PrimaryLocationCountry',''),listed_date=item.get('PostedDate'))
 first=await fetch_page(0);rows=first.get('requisitionList',[]);total=first.get('TotalJobsCount',len(rows));step=len(rows)
 cap=total if inventory else min(total,300)
 return await _paged_collect(name,total,rows,step,cap,fetch_page,lambda d:d.get('requisitionList',[]),make_job,inventory,term,start_offset=start_off)


async def oracle_detail(client,job):
 from .sources import plain,timestamp
 from .parsing import experience,skills_in
 name,base,site,web=ORACLE[job['source']]
 identity=job['source_id']
 if not re.fullmatch('[A-Za-z0-9_-]+',identity):raise ValueError('Invalid employer requisition.')
 r=await client.get(base+'/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails',params={'onlyData':'true','finder':f'ById;Id={identity},siteNumber={site}'});r.raise_for_status()
 rows=r.json().get('items',[])
 if not rows or str(rows[0].get('Id'))!=identity:raise ValueError('Employer did not return the requested opening.')
 item=rows[0]
 body='\n'.join(plain(item.get(k) or '') for k in ['ExternalDescriptionStr','ExternalResponsibilitiesStr','ExternalQualificationsStr'])
 if not body.strip():raise ValueError('Employer description unavailable.')
 job.update(description=body[:40000],published_at=timestamp(item.get('ExternalPostedStartDate')),valid_through=timestamp(item.get('ExternalPostedEndDate')),country_code=item.get('PrimaryLocationCountry') or job.get('country_code',''),location=item.get('PrimaryLocation') or job['location'],workplace=workplace(item.get('WorkplaceType')),experience=experience(body),skills=skills_in(body),needs_details=False)
 return job


async def _amazon_query(client,key,filters,term):
 from .sources import plain
 inventory=bool(getattr(filters,'inventory',False))
 ckpt=getattr(filters,'checkpoint',None) if inventory else None
 start_off=ckpt.get('next_offset') if isinstance(ckpt,dict) and ckpt.get('term',term)==term else None
 base_params={'base_query':term,'offset':0,'result_limit':100,'sort':'recent'}
 if public_sources.india_scope(filters):base_params['country']='IND'
 async def fetch_page(off):
  r=await client.get('https://www.amazon.jobs/en/search.json',params={**base_params,'offset':off});r.raise_for_status();data=r.json()
  if data.get('error'):raise ValueError('Employer search could not be completed.')
  return data
 def make_job(item):
  path=item.get('job_path','')
  if not path.startswith('/en/jobs/') or '..' in path:return None
  body=plain(item.get('description',''))+'\nRequired qualifications\n'+plain(item.get('basic_qualifications',''))+'\nPreferred qualifications\n'+plain(item.get('preferred_qualifications',''))
  published=None
  try:published=datetime.strptime(item.get('posted_date',''),'%B %d, %Y').replace(tzinfo=timezone.utc).isoformat()
  except ValueError:pass
  locations=[item.get('location','')];country='IN' if item.get('country_code')=='IND' else item.get('country_code','')
  for raw in item.get('locations',[]):
   try:loc=json.loads(raw) if isinstance(raw,str) else raw
   except ValueError:continue
   if isinstance(loc,dict) and loc.get('location'):locations.append(loc['location'])
  job=enterprise.generic_job(key,'Amazon',item.get('id_icims') or item['id'],item.get('title',''),', '.join(dict.fromkeys(locations)),body,'https://www.amazon.jobs'+path,published,country_code=country,hiring_entity=item.get('company_name',''),date_precision='day')
  job['date_basis']='Employer posting date (day precision, UTC convention); update time is not publication.'
  return job
 first=await fetch_page(0);rows=first.get('jobs',[]);total=int(first.get('hits',len(rows)));step=len(rows)
 cap=total if inventory else min(total,500)
 return await _paged_collect('Amazon',total,rows,step,cap,fetch_page,lambda d:d.get('jobs',[]),make_job,inventory,term,start_offset=start_off)


async def expanded_search(client,key,filters,fetch):
 jobs={};notices=[];started=time.monotonic();inventory=bool(getattr(filters,'inventory',False))
 sink={'jobs':{},'notices':[],'deadline':None if inventory else started+22}
 token=_VARIANT_CTX.set(sink)
 partial=False;pages_completed=0;authoritative_total=None;checkpoint=None
 try:
  for term in enterprise.search_terms(filters):
   remaining=22-(time.monotonic()-started)
   if not inventory and jobs and remaining<3:
    partial=True;checkpoint={'next_term':term}
    notices.append('Some search variants reached the source budget; verified results from earlier variants were retained.');break
   try:
    coro=fetch(client,key,filters,term)
    rows=await (coro if inventory else asyncio.wait_for(coro,timeout=max(5,remaining)))
   except asyncio.CancelledError:raise
   except (httpx.HTTPError,ValueError,TimeoutError):
    if sink['jobs']:
     jobs.update(sink['jobs']);partial=True;checkpoint={'term':term}
     notices.append('A search variant timed out or failed; earlier verified pages were retained.');break
    if not jobs:raise
    partial=True;checkpoint={'term':term}
    notices.append('Some search variants were unavailable; verified results from other variants were retained.');break
   jobs.update({j['id']:j for j in rows});notices.extend(getattr(rows,'notices',[]))
   pages_completed+=(getattr(rows,'pages_completed',None) or 1)
   if getattr(rows,'authoritative_total',None) is not None:authoritative_total=max(authoritative_total or 0,rows.authoritative_total)
   if getattr(rows,'completeness',None)=='partial' or getattr(rows,'truncated',False):
    partial=True;checkpoint=checkpoint or getattr(rows,'checkpoint',None)
  comp='partial' if partial or notices else 'complete'
  return enterprise.Listings(jobs.values(),list(dict.fromkeys(notices)),completeness=comp,authoritative_total=authoritative_total,pages_completed=pages_completed,truncated=partial,checkpoint=checkpoint)
 finally:
  _VARIANT_CTX.reset(token)

async def oracle(client,key,filters):return await expanded_search(client,key,filters,_oracle_query)
async def amazon(client,key,filters):return await expanded_search(client,key,filters,_amazon_query)
