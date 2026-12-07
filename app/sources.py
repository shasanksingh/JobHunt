import asyncio
from datetime import datetime,timezone
import hashlib
from html.parser import HTMLParser
from html import unescape
import json
import re
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
import httpx
from .parsing import experience,skills_in

BOARDS=[
 ('greenhouse:anthropic','Anthropic'),('greenhouse:databricks','Databricks'),('greenhouse:mongodb','MongoDB'),('greenhouse:elastic','Elastic'),('greenhouse:twilio','Twilio'),('greenhouse:stripe','Stripe'),('greenhouse:rubrik','Rubrik'),('greenhouse:okta','Okta'),('greenhouse:scaleai','Scale AI'),('lever:palantir','Palantir'),('ashby:cohere','Cohere'),('ashby:openai','OpenAI'),('ashby:cursor','Cursor'),('ashby:perplexity','Perplexity'),('ashby:Notion','Notion')]
NAMES=dict(BOARDS)
from . import enterprise
BOARDS.extend(enterprise.WORKDAY)
BOARDS.extend((key,value[0]) for key,value in enterprise.PORTALS.items())
from . import public_sources
BOARDS.extend(public_sources.BOARDS)
from . import large_employers
from . import additional_sources,broad_jobs,targeted_employers
from . import icims,eightfold,darwinbox,zoho,public_ats,workable,avature
BOARDS=list((k,v[0]) for k,v in zoho.BOARDS.items())+BOARDS
BOARDS=[('headcount:public','Broad public job index')]+targeted_employers.BOARDS+additional_sources.BOARDS+large_employers.BOARDS+icims.BOARDS+eightfold.BOARDS+darwinbox.BOARDS+BOARDS
from pathlib import Path
_directory=Path(__file__).resolve().parents[1]/'data/verified-boards.json'
if _directory.exists():
    for row in json.loads(_directory.read_text(encoding='utf-8')):
        if re.fullmatch(r'(greenhouse|lever|ashby|smartrecruiters):[A-Za-z0-9_-]{1,80}',row.get('id','')):BOARDS.append((row['id'],row['name']))
_seen=set();BOARDS=[(k,n) for k,n in BOARDS if not (k.casefold() in _seen or _seen.add(k.casefold()))]
NAMES.update(BOARDS)
MARKETS={}
# The candidate directory is not proof of a working feed. Retain established
# connections and enable additions only after the public-feed audit succeeds.
_registry=Path(__file__).resolve().parents[1]/'data/source-registry.json'
if _registry.exists():
    _rows=json.loads(_registry.read_text(encoding='utf-8'))
    NAMES.update((r['id'],r['name']) for r in _rows)
    MARKETS={r['id']:r.get('markets',[]) for r in _rows}
    _active={r['id']:r['name'] for r in _rows if r.get('active')}
    _order=list(dict.fromkeys([k for k,n in BOARDS]+list(_active)))
    BOARDS=[(k,_active[k]) for k in _order if k in _active]



class Plain(HTMLParser):
    def __init__(self):super().__init__();self.parts=[];self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ['script','style']:self.skip+=1
        if tag in ['p','li','div','br','h1','h2','h3']:self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ['script','style']:self.skip=max(0,self.skip-1)
        if tag in ['p','li','div']:self.parts.append('\n')
    def handle_data(self,data):
        if not self.skip:self.parts.append(data)


def plain(text):
    parser=Plain();parser.feed(unescape(text or ''))
    return re.sub(r'\n\s*\n+','\n',''.join(parser.parts)).strip()


def timestamp(value):
    if not value:return None
    try:
        if isinstance(value,(float,int)):return datetime.fromtimestamp(value/1000 if value>10**11 else value,tz=timezone.utc).isoformat()
        date=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc).isoformat()
    except (ValueError,OverflowError,OSError):return None


def clean_url(value):
    try:
        parts=urlsplit(value or '')
        if parts.scheme!='https' or not parts.hostname:return ''
        query=[(k,v) for k,v in parse_qsl(parts.query) if not k.startswith('utm_') and k not in ['source','ref','src']]
        return urlunsplit((parts.scheme,parts.netloc,parts.path,urlencode(query),''))
    except ValueError:return ''


def validate_source(key):
    if key in avature.PORTALS:return key.split(':',1)
    if key.startswith('workable:'):
        workable.tenant(key);return key.split(':',1)
    if key.startswith('zoho:'):
        zoho.parts(key);return key.split(':',1)
    if key.startswith(('recruitee:','breezy:')):
        public_ats.parts(key);return key.split(':',1)
    if key in targeted_employers.BASE:return key.split(':',1)
    if key.startswith('rippling:'):
        targeted_employers.validate_rippling(key);return key.split(':',1)
    if key=='headcount:public':return key.split(':',1)
    if key.startswith('keka:'):
        additional_sources.keka_base(key);return key.split(':',1)
    if key=='bofa:careers':return key.split(':',1)
    if key in large_employers.ORACLE or key=='amazon:jobs':return key.split(':',1)
    if key in enterprise.PORTALS or key in public_sources.CAREERS:return key.split(':',1)
    if key.startswith('workday:'):
        enterprise.workday_parts(key);return key.split(':',1)
    if key.startswith('icims:'):
        icims.validate_key(key);return key.split(':',1)
    if key in eightfold.APPLY_API:
        eightfold.validate_key(key);return key.split(':',1)
    if key.startswith('darwinbox:'):
        darwinbox.validate_key(key);return key.split(':',1)
    if not re.fullmatch(r'(greenhouse|lever|ashby|smartrecruiters):[A-Za-z0-9_-]{1,80}',key):raise ValueError('Sources must use greenhouse:board, lever:board or ashby:board.')
    return key.split(':',1)


def normalize(key,raw):
    provider,slug=validate_source(key);company=NAMES.get(key,slug)
    if provider=='greenhouse':
        body=plain(raw.get('content',''));location=raw.get('location',{}).get('name','')
        data={'source_id':str(raw['id']),'title':raw.get('title',''),'location':location,'description':body,'published_at':timestamp(raw.get('first_published')),'updated_at':timestamp(raw.get('updated_at')),'apply_url':clean_url(raw.get('absolute_url')),'workplace':'remote' if re.search(r'\bremote\b',location,re.I) else 'hybrid' if re.search(r'\bhybrid\b',location,re.I) else 'unspecified','salary':''}
    elif provider=='lever':
        body=raw.get('descriptionPlain','')+'\n'+'\n'.join(plain(row.get('content','')) for row in raw.get('lists',[]))+'\n'+raw.get('additionalPlain','')
        locations=raw.get('categories',{}).get('allLocations',[]) or [raw.get('categories',{}).get('location','')]
        data={'source_id':str(raw['id']),'title':raw.get('text',''),'location':', '.join(locations),'description':body.strip(),'published_at':timestamp(raw.get('createdAt')),'updated_at':None,'apply_url':clean_url(raw.get('applyUrl') or raw.get('hostedUrl')),'workplace':{'on-site':'onsite'}.get(raw.get('workplaceType'),raw.get('workplaceType','unspecified')),'salary':raw.get('salaryDescriptionPlain','')[:500]}
    else:
        locations=[raw.get('location','')]+[r.get('location','') for r in raw.get('secondaryLocations',[])]
        data={'source_id':str(raw.get('id') or raw.get('jobUrl')),'title':raw.get('title',''),'location':', '.join(dict.fromkeys(locations)),'description':raw.get('descriptionPlain') or plain(raw.get('descriptionHtml','')),'published_at':timestamp(raw.get('publishedAt')),'updated_at':None,'apply_url':clean_url(raw.get('applyUrl') or raw.get('jobUrl')),'workplace':{'remote':'remote','hybrid':'hybrid','onsite':'onsite'}.get(str(raw.get('workplaceType','')).lower(),'unspecified'),'salary':raw.get('compensation',{}).get('compensationTierSummary','')[:500]}
    if provider=='ashby':
        addresses=[(raw.get('address') or {}).get('postalAddress') or {}]+[(loc.get('address') or {}).get('postalAddress') or loc.get('address') or {} for loc in raw.get('secondaryLocations',[])]
        countries={str(address.get('addressCountry') or '').strip().upper() for address in addresses if isinstance(address,dict)}-{''}
        data['country_code']='IN' if countries&{'IN','IND','INDIA'} else next(iter(countries)) if len(countries)==1 else ''
    data.update(source=key,company=company,date_basis='last published' if provider=='ashby' else 'published/created',experience=experience(data['description']),skills=skills_in(data['description']))
    data['id']=hashlib.sha256((key+':'+data['source_id']).encode()).hexdigest()[:32]
    if len(data['description'])>40000:data['description']=data['description'][:40000];data['description_truncated']=True
    return data


async def fetch_json(client,url):
    chunks=[];size=0
    async with client.stream('GET',url) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            size+=len(chunk)
            if size>16*1024*1024:raise ValueError('Source response exceeded 16 MB.')
            chunks.append(chunk)
    return json.loads(b''.join(chunks))


async def fetch_board(client,key,filters=None):
    if key in avature.PORTALS:return await avature.fetch(client,key,filters)
    if key.startswith('workable:'):return await workable.fetch(client,key,filters)
    if key.startswith('zoho:'):return await zoho.fetch(client,key,filters)
    if key.startswith(('recruitee:','breezy:')):return await public_ats.fetch(client,key,filters)
    provider,slug=validate_source(key)
    if key in targeted_employers.BASE and key.startswith('phenom:'):return await targeted_employers.phenom(client,key,filters)
    if provider=='rippling':return await targeted_employers.rippling(client,key,filters)
    if key=='career:hsbc':return await targeted_employers.hsbc(client,key,filters)
    if provider=='headcount':return await broad_jobs.search(client,key,filters)
    if provider=='keka':return await additional_sources.keka(client,key,filters)
    if provider=='bofa':return await additional_sources.bofa(client,key,filters)
    if provider=='oracle':return await large_employers.oracle(client,key,filters)
    if provider=='amazon':return await large_employers.amazon(client,key,filters)
    if provider=='icims':return await icims.search(client,key,filters)
    if provider=='eightfold':return await eightfold.search(client,key,filters)
    if provider=='darwinbox':return await darwinbox.search(client,key,filters)
    if provider=='smartrecruiters':return await public_sources.smartrecruiters(client,key,filters)
    if key in public_sources.CAREERS:return await public_sources.career_search(client,key,filters)
    if provider=='workday':return await enterprise.workday(client,key,filters)
    if provider=='career':return await enterprise.career(client,key,filters)
    if provider=='greenhouse':
        obj=await fetch_json(client,f'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true');rows=obj.get('jobs',[])
    elif provider=='ashby':
        obj=await fetch_json(client,f'https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true');rows=[r for r in obj.get('jobs',[]) if r.get('isListed',True)]
    else:
        rows=[]
        for offset in range(0,3000,100):
            batch=await fetch_json(client,f'https://api.lever.co/v0/postings/{slug}?mode=json&skip={offset}&limit=100')
            if not isinstance(batch,list):raise ValueError('Unexpected Lever response.')
            rows.extend(batch)
            if len(batch)<100:break
        else:raise ValueError('Board exceeded the configured pagination limit; results were not silently truncated.')
    result=[]
    if len(rows)>6000:raise ValueError('Board exceeded the configured job limit.')
    for row in rows:
        try:
            job=normalize(key,row)
            if job['title'] and job['apply_url']:result.append(job)
        except (ValueError,KeyError,TypeError):continue
    return enterprise.Listings(result,completeness='complete',authoritative_total=len(result),pages_completed=1,truncated=False)


async def enrich_date(client,job):
    if job.get('needs_details') and job['source'] in avature.PORTALS:return await avature.detail(client,job)
    if job['source'].startswith('workable:'):return await workable.detail(client,job)
    if job['source'].startswith('zoho:'):return await zoho.detail(client,job)
    if job['source'].startswith(('recruitee:','breezy:')):return await public_ats.detail(client,job)
    if job.get('needs_details'):
        if job['source'] in targeted_employers.BASE or job['source'].startswith('rippling:'):return await targeted_employers.detail(client,job)
        if job['source']=='bofa:careers':return await additional_sources.bofa_detail(client,job)
        if job['source'] in large_employers.ORACLE:return await large_employers.oracle_detail(client,job)
        if job['source'].startswith('smartrecruiters:'):return await public_sources.smart_detail(client,job)
        if job['source'] in public_sources.CAREERS:return await public_sources.career_detail(client,job)
        if job['source'].startswith('workday:'):return await enterprise.workday_detail(client,job)
        if job['source'].startswith('career:'):return await enterprise.career_detail(client,job)
        if job['source'].startswith('icims:'):return await icims.icims_detail(client,job)
        if job['source'].startswith('eightfold:'):return await eightfold.eightfold_detail(client,job)
        if job['source'].startswith('darwinbox:'):return await darwinbox.darwinbox_detail(client,job)
    if job['source'].startswith('greenhouse:') and not job['published_at']:
        _,slug=validate_source(job['source'])
        obj=await fetch_json(client,f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job['source_id']}")
        job['published_at']=timestamp(obj.get('first_published'))
    return job


def connected_boards():
    from . import db
    boards=dict(BOARDS)
    for row in db.query('SELECT source_key,company FROM employer_connections'):
        try:validate_source(row['source_key'])
        except ValueError:continue
        boards[row['source_key']]=row['company'];NAMES[row['source_key']]=row['company']
    return list(boards.items())
