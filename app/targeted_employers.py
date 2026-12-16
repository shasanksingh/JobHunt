"""Allowlisted public SSR/API feeds: Phenom, Rippling and HSBC career pages."""
import asyncio,json,re
import httpx
from urllib.parse import quote,urlsplit
from . import enterprise

BOARDS=[('phenom:idfcfirst','IDFC FIRST Bank'),('rippling:birdeye-inc','Birdeye'),('rippling:rippling','Rippling'),('rippling:opendoor','Opendoor'),('career:hsbc','HSBC'),('smartrecruiters:SAPITBusinessSysteme','SAP IT Business Systeme'),('smartrecruiters:WEQTechnologies','WEQ Technologies')]
BASE={'phenom:idfcfirst':'https://careers.idfcfirst.bank.in','rippling:birdeye-inc':'https://ats.rippling.com','rippling:rippling':'https://ats.rippling.com','rippling:opendoor':'https://ats.rippling.com','career:hsbc':'https://portal.careers.hsbc.com'}

BASE['phenom:healthineers']='https://careers.siemens-healthineers.com'
BOARDS.append(('phenom:healthineers','Siemens Healthineers'))
PHENOM_PATHS={'phenom:idfcfirst':'/in/en','phenom:healthineers':'/global/en'}


def validate_rippling(key):
    if not re.fullmatch(r'rippling:[a-z0-9][a-z0-9-]{0,79}',key) or key.split(':')[1] in ('www','app','api','support','login'):raise ValueError('Unsupported Rippling employer board.')
    return key.split(':',1)[1]

def phenom_data(html):
    match=re.search(r'phApp.ddo\s*=\s*',html)
    if not match:raise ValueError('Public job data was not present on the employer page.')
    return json.JSONDecoder().raw_decode(html[match.end():])[0]

def phenom_job(raw,key='phenom:idfcfirst'):
    from .sources import plain
    identity=raw['jobId'];title=raw['title']
    if not re.fullmatch(r'[A-Za-z0-9-]+',identity):raise ValueError('Invalid employer identifier.')
    company=dict(BOARDS).get(key,key.split(':')[1].replace('-',' ').title())
    base=BASE.get(key,'')
    path_prefix=PHENOM_PATHS[key]
    path=path_prefix+'/job/'+quote(identity)+'/'+quote(re.sub(r'[^A-Za-z0-9]+','-',title).strip('-'))
    body=plain(raw.get('description') or '')
    return enterprise.generic_job(key,company,identity,title,raw.get('location',''),body,base+path,raw.get('postedDate'),needs_details=not bool(body),country_code='IN' if str(raw.get('country','')).casefold()=='india' or key=='phenom:idfcfirst' else '',date_precision='day' if re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(raw.get('postedDate',''))) else 'timestamp' if raw.get('postedDate') else None)

async def phenom(client,key,filters):
    jobs={};notices=[];pages_completed=0;truncated=False;total_hits=None
    base=BASE.get(key)
    if not base:raise ValueError(f'Phenom employer {key} not configured.')
    for term in enterprise.search_terms(filters):
        seen_in_term=set()
        for offset in range(0,100,10):
            response=await client.get(base+PHENOM_PATHS[key]+'/search-results',params={'keywords':term,'from':offset});response.raise_for_status()
            pages_completed+=1
            data=phenom_data(response.text).get('eagerLoadRefineSearch',{});raw=data.get('data',{}).get('jobs',[])
            total_hits=data.get('totalHits') if isinstance(data.get('totalHits'),int) else total_hits
            page_ids=set()
            for row in raw:
                job=phenom_job(row,key);jobs[job['id']]=job;page_ids.add(job['id'])
            if not raw or offset+len(raw)>=data.get('totalHits',0):break
            if page_ids and page_ids<=seen_in_term:
                truncated=True;notices.append('Employer pagination did not advance; additional openings may be missing.');break
            seen_in_term.update(page_ids)
        else:
            truncated=True;notices.append('Employer search returned more than 100 postings for a search variant.')
    return enterprise.Listings(jobs.values(),notices,completeness='partial' if truncated or notices else 'complete',authoritative_total=total_hits,pages_completed=pages_completed,truncated=truncated)

class _RipplingUnavailableError(ValueError):
    pass

def _rippling_board_matches(raw,slug):
    url=(raw.get('url') or '').strip()
    if url:
        u=urlsplit(url)
        parts=[p for p in u.path.split('/') if p]
        if u.scheme!='https' or u.hostname not in ('ats.rippling.com','ats.us1.rippling.com') or not parts or parts[0]!=slug:
            return False
    board=raw.get('board')
    if isinstance(board,dict) and board.get('slug') and board['slug']!=slug:return False
    if isinstance(board,str) and board and board!=slug:return False
    return True

def rippling_api_job(key,company,raw,expected_id=None):
    from .sources import plain,clean_url
    slug=validate_rippling(key)
    if not isinstance(raw,dict):raise ValueError('Unexpected Rippling posting payload.')
    if raw.get('unlistedFromSearch') or raw.get('activeJobApplication') is False or str(raw.get('status','')).lower() in {'closed','inactive','expired','archived'}:
        raise _RipplingUnavailableError('Posting is no longer publicly listed.')
    identity=str(raw.get('uuid',''))
    if not re.fullmatch('[a-f0-9-]{36}',identity):raise ValueError('Invalid public posting identifier.')
    if expected_id is not None and identity!=str(expected_id):
        raise _RipplingUnavailableError('Employer did not return the requested opening.')
    if not _rippling_board_matches(raw,slug):
        raise _RipplingUnavailableError('Employer board identity did not match.')
    desc=raw.get('description',{});body=desc.get('role','') if isinstance(desc,dict) else str(desc or '')
    clean_body=plain(body)
    posted=(raw.get('jsonLd') or {}).get('datePosted') if isinstance(raw.get('jsonLd'),dict) else None
    locs=raw.get('workLocations') or ([raw['workLocation'].get('label','')] if isinstance(raw.get('workLocation'),dict) else [])
    url=clean_url(raw.get('url') or '') or f'https://ats.rippling.com/{slug}/jobs/{identity}'
    if urlsplit(url).hostname not in ('ats.rippling.com','ats.us1.rippling.com'):url=f'https://ats.rippling.com/{slug}/jobs/{identity}'
    job=enterprise.generic_job(key,raw.get('companyName') or company,identity,raw.get('name',''),', '.join(str(x) for x in locs if x),clean_body,url,posted,needs_details=not bool(clean_body.strip()),record_created_at=raw.get('createdOn'))
    job['date_basis']='Employer datePosted when supplied; createdOn is retained separately and is not treated as publication.'
    return job

def rippling_job(html,key='rippling:birdeye-inc',company='Birdeye',expected_id=None):
    match=re.search(r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',html,re.S)
    if not match:raise ValueError('Public employer job data was unavailable.')
    data=json.loads(match[1])['props']['pageProps']['apiData'];raw=data['jobPost']
    if 'workLocations' not in raw and data.get('workLocations'):raw={**raw,'workLocations':data['workLocations']}
    return rippling_api_job(key,company,raw,expected_id=expected_id)

async def rippling(client,key,filters):
    slug=validate_rippling(key)
    from .sources import NAMES
    company=NAMES.get(key,dict(BOARDS).get(key,slug.replace('-',' ').title()))
    response=await client.get(f'https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs');response.raise_for_status()
    rows=response.json()
    if not isinstance(rows,list):raise ValueError('Unexpected Rippling employer response.')
    jobs=[]
    for raw in rows:
        try:jobs.append(rippling_api_job(key,company,raw))
        except (ValueError,KeyError,TypeError):continue
    if not jobs:raise ValueError('No public employer job links were found.')
    return enterprise.Listings(jobs,completeness='complete',authoritative_total=len(jobs),pages_completed=1,truncated=False)

async def hsbc(client,key,filters):
    from .sources import plain
    jobs={};notices=[];pages_completed=0;truncated=False
    for term in enterprise.search_terms(filters):
        previous=set()
        for offset in range(0,60,10):
            r=await client.get(BASE[key]+'/careers',params={'query':term,'location':'India','start':offset});r.raise_for_status()
            pages_completed+=1
            paths=list(dict.fromkeys(re.findall(r'/careers/job/\d+',r.text)))
            current=set(paths)
            if current==previous:
                truncated=True;notices.append('Employer pagination did not advance; additional openings may be missing.');break
            previous=current
            for path in paths:
                identity=path.rsplit('/',1)[1]
                job=enterprise.generic_job(key,'HSBC',identity,'','India','',BASE[key]+path,needs_details=True)
                jobs[job['id']]=job
            if len(paths)<10:break
        else:
            truncated=True;notices.append('Employer search reached its public-page listing limit.')
    return enterprise.Listings(jobs.values(),notices,completeness='partial' if truncated or notices else 'complete',pages_completed=pages_completed,truncated=truncated)

async def detail(client,job):
    key=job['source']
    if key.startswith('rippling:'):
        slug=validate_rippling(key);expected_id=str(job['source_id']);data=None
        try:
            r=await client.get(f'https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs/{expected_id}');r.raise_for_status()
            data=rippling_api_job(key,job['company'],r.json(),expected_id=expected_id)
        except _RipplingUnavailableError:raise
        except (httpx.HTTPError,ValueError,KeyError,TypeError):data=None
        if not data or not data.get('description','').strip():
            u=urlsplit(job['apply_url'])
            parts=[p for p in u.path.split('/') if p]
            if u.scheme!='https' or u.hostname not in ('ats.rippling.com','ats.us1.rippling.com') or not parts or parts[0]!=slug:
                raise ValueError('Unsupported employer detail host.')
            r=await client.get(job['apply_url']);r.raise_for_status()
            data=rippling_job(r.text,key,job['company'],expected_id=expected_id)
        if not data or not data.get('description','').strip():
            raise ValueError('Employer job description was empty.')
        job.update({k:v for k,v in data.items() if k not in ['id','source_id','source']});job['needs_details']=False
        return job
    if key not in BASE or urlsplit(job['apply_url']).hostname!=urlsplit(BASE[key]).hostname:raise ValueError('Unsupported employer detail host.')
    r=await client.get(job['apply_url']);r.raise_for_status()
    if key.startswith('phenom:'):data=phenom_job(phenom_data(r.text)['jobDetail']['data']['job'],key)
    elif key=='career:hsbc':
        rows=enterprise.jsonld_jobs(r.text,key,'HSBC',job['apply_url'])
        if not rows:raise ValueError('Employer JobPosting data was unavailable.')
        data=rows[0]
    else:data=rippling_job(r.text,key,job['company'],expected_id=str(job['source_id']))
    if not data.get('description','').strip():raise ValueError('Employer job description was empty.')
    job.update({k:v for k,v in data.items() if k not in ['id','source_id','source']});job['needs_details']=False
    return job
