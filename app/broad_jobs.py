"""Supplement employer feeds with a documented public job index; never send resumes."""
import asyncio,json,os,re,time
from datetime import datetime,timedelta,timezone
import httpx
from . import enterprise,public_sources

MCP_URL='https://api.headcountlabs.com/mcp/public'
API_URL='https://api.headcountlabs.com/v1/jobs/search'
STATE={'session':None,'next_call':0.0,'lock':asyncio.Lock(),'request_id':0}


def value(field):
 if isinstance(field,dict):return field.get('value') if field.get('state') in ['known','derived'] else None
 return field


def payload(result):
 if result.get('error'):raise ValueError('The public job index returned a protocol error.')
 body=result.get('result',{})
 data=body.get('structuredContent')
 if not isinstance(data,dict):
  text=next((x.get('text','') for x in body.get('content',[]) if x.get('type')=='text'),'{}')
  try:data=json.loads(text)
  except ValueError:raise ValueError('The public job index did not return structured data.') from None
 if body.get('isError'):
  if 'rate_limit' in json.dumps(data).lower():
   response=httpx.Response(429,request=httpx.Request('POST',MCP_URL),headers={'Retry-After':str(data.get('retry_after_seconds',60))})
   raise httpx.HTTPStatusError('Public index rate limit reached.',request=response.request,response=response)
  raise ValueError('The public job index could not complete this search.')
 return data


async def public_call(client,name,arguments):
 async with STATE['lock']:
  headers={'Accept':'application/json, text/event-stream'}
  if STATE['session'] is None:
   r=await client.post(MCP_URL,headers=headers,json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'JobHunt','version':'1.0'}}});r.raise_for_status()
   STATE['session']=r.headers.get('mcp-session-id','')
  headers['Mcp-Session-Id']=STATE['session']
  remaining=STATE['next_call']-time.monotonic()
  if remaining>0:await asyncio.sleep(remaining)
  STATE['request_id']+=1
  try:
   r=await client.post(MCP_URL,headers=headers,json={'jsonrpc':'2.0','id':STATE['request_id']+1,'method':'tools/call','params':{'name':name,'arguments':arguments}});r.raise_for_status()
   if len(r.content)>5*1024*1024:raise ValueError('Public index reply exceeded the response budget.')
   return payload(r.json())
  finally:STATE['next_call']=time.monotonic()+3.1


def query_filters(filters):
 query={'currentness':'current'}
 if public_sources.india_scope(filters):query['country']='IN'
 elif filters.locations:query['location']=' '.join(filters.locations[:2])[:200]
 roles=' '.join(filters.roles).lower()
 if re.search(r'gen\s*ai|generative|\bai\b|llm',roles):
  # Public anonymous pages are small: spend them on identifiable AI roles, not company marketing mentions.
  query['title_advanced']='(AI OR GenAI OR LLM OR agentic OR scientist OR "machine learning" OR NLP) AND NOT (sales OR marketing OR recruiter)'
 elif filters.roles:query['title_advanced']=' OR '.join('"'+r.replace('"',' ')+'"' for r in filters.roles)[:400]
 if filters.companies:query['company']=filters.companies[:10]
 if filters.workplace!='any':query['work_arrangement']='in_person' if filters.workplace=='onsite' else filters.workplace
 # Date-only upstream windows are widened by one day; exact local checks are authoritative.
 start=(datetime.now(timezone.utc)-timedelta(days=filters.lookback_days+1)).date() if filters.date_mode=='days' else filters.date_from-timedelta(days=1)
 query['posted_since']=start.isoformat()
 return query


def normalize(row,key='headcount:public'):
 from .sources import clean_url,plain
 from .matching import parse_time
 if row.get('currentness')!='current' or row.get('stale') is True or row.get('description_truncated') is True:return None
 company=value(row.get('employer_name'));title=value(row.get('title'));body=value(row.get('description'))
 if not company or not title or not body:return None
 postings=[p for p in row.get('postings',[]) if p.get('posting_status') in ['listed','active','open']]
 if not postings:return None
 dates=[p.get('source_posted_at') for p in postings if parse_time(p.get('source_posted_at'))]
 posted=min(dates,key=parse_time) if dates else None
 chosen=next((p for p in postings if clean_url(value(p.get('posting_url')))),None)
 if not chosen:return None
 url=clean_url(value(chosen.get('posting_url')));locations=[];countries=[]
 for raw in row.get('locations',[]):
  loc=value(raw)
  if isinstance(loc,dict):
   locations.append(', '.join(str(loc.get(k,'')) for k in ['city','state','country'] if loc.get(k)))
   if loc.get('country'):countries.append(loc['country'])
 arrangement=value(row.get('work_arrangement'));arrangement={'in_person':'onsite'}.get(arrangement,arrangement)
 job=enterprise.generic_job(key,str(company),row['job_id'],str(title),'; '.join(locations),plain(str(body)),url,posted,workplace=arrangement if arrangement in ['remote','hybrid','onsite'] else 'unspecified',country_code='IN' if 'IN' in countries else countries[0] if countries else '')
 job.update(date_basis='Original source_posted_at from public posting evidence; discovery/update dates are not publication.',original_source=chosen.get('source',''),source_posting_id=chosen.get('source_posting_id'),index_checked_at=chosen.get('last_completed_fetch_at'),data_provenance='Public job index with employer posting links')
 attribution=chosen.get('attribution') or {}
 if attribution.get('required'):
  link=clean_url(attribution.get('link'))
  if not link or not attribution.get('text'):return None
  job['required_attribution']={'text':str(attribution['text'])[:300],'url':link}
 return job


async def search(client,key,filters):
 query=query_filters(filters);jobs={};cursor=None;notices=[];completed_pages=0;started=time.monotonic();token=os.environ.get('HEADCOUNTLABS_API_KEY','').strip()
 for page in range(4):
  remaining=27-(time.monotonic()-started)
  if remaining<1:notices.append('The supplementary index reached its time budget; verified pages are retained.');break
  async def page_request():
   if token:
    body={**query,'limit':100,'description_format':'text'}
    if cursor:body['cursor']=cursor
    r=await client.post(API_URL,headers={'Authorization':'Bearer '+token},json=body);r.raise_for_status();return r.json()
   args={'filters':query,'limit':10,'descriptions':'full','view':'full','sort':'updated'}
   if cursor:args['cursor']=cursor
   return await public_call(client,'search_jobs',args)
  try:data=await asyncio.wait_for(page_request(),timeout=min(16 if page==0 else 8,remaining))
  except (httpx.HTTPError,ValueError,TimeoutError):
   if not jobs:raise
   notices.append('An additional index page was unavailable; earlier verified records were retained.');break
  completed_pages+=1
  for row in data.get('data',[]):
   job=normalize(row,key)
   if job:jobs[job['id']]=job
  cursor=data.get('next_cursor')
  if not cursor:break
 if cursor:notices.append(f'The broad job index has more results; {completed_pages} public pages were verified in this pass.')
 if not token:notices.append('The supplementary public job index has anonymous request and page limits; it is not a complete employer inventory.')
 truncated=bool(cursor) or any('unavailable' in n or 'budget' in n for n in notices)
 return enterprise.Listings(jobs.values(),notices,completeness='partial' if truncated or not token else 'complete',pages_completed=completed_pages,truncated=truncated)
