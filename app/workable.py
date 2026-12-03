"""Documented public Workable feed; every widget record is revalidated as public/open."""
import re
from . import enterprise


def tenant(key):
    m=re.fullmatch(r'workable:([A-Za-z0-9][A-Za-z0-9-]{0,79})',key)
    if not m or m[1].lower() in {'www','api','apply','help','support','accounts','admin','j'}:raise ValueError('Use a public Workable employer career URL.')
    return m[1]


def normalize(key,company,row,verified=False):
    from .sources import plain,timestamp
    slug=tenant(key);code=str(row.get('shortcode',''))
    if not re.fullmatch(r'[A-Za-z0-9]{1,30}',code) or not row.get('title'):return None
    if row.get('isInternal') is True or verified and row.get('state')!='published':return None
    locs=row.get('locations') or [row.get('location') or row];places=[];countries=[]
    for loc in locs:
        if not isinstance(loc,dict):continue
        places.append(', '.join(str(loc.get(k) or '') for k in ('city','region','country') if loc.get(k)))
        country=loc.get('countryCode') or loc.get('country_code') or ('IN' if loc.get('country')=='India' else loc.get('country') if isinstance(loc.get('country'),str) and len(loc['country'])==2 else '')
        if country:countries.append(str(country).upper())
    body='\n'.join(plain(row.get(k) or '') for k in ('description','requirements','benefits')).strip()
    posted=row.get('published') if verified else row.get('published_on')
    workplace=row.get('workplace')
    if workplace not in ('onsite','hybrid','remote'):workplace='remote' if row.get('remote') is True or row.get('telecommuting') is True else 'unspecified'
    job=enterprise.generic_job(key,company,code,row['title'],'; '.join(dict.fromkeys(places)),body,f'https://apply.workable.com/{slug}/j/{code}/',posted,workplace=workplace,country_code='IN' if 'IN' in countries else countries[0] if len(set(countries))==1 else '',needs_details=not verified or not bool(body))
    job['date_precision']='day' if re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(posted)) else 'timestamp' if timestamp(posted) else None
    job['date_basis']='Employer published_on/published; widget jobs are revalidated against active public details.'
    return job


async def fetch(client,key,filters=None):
    from .sources import fetch_json
    data=await fetch_json(client,f'https://apply.workable.com/api/v1/widget/accounts/{tenant(key)}?details=true')
    if not isinstance(data,dict) or not isinstance(data.get('jobs'),list):raise ValueError('Unexpected public Workable feed schema.')
    jobs=[]
    for row in data['jobs']:
        job=normalize(key,data.get('name') or tenant(key),row)
        if job:jobs.append(job)
    return enterprise.Listings(jobs,completeness='unknown',pages_completed=1)


async def detail(client,job):
    from .sources import fetch_json
    data=await fetch_json(client,f'https://apply.workable.com/api/v2/accounts/{tenant(job["source"])}/jobs/{job["source_id"]}')
    if not isinstance(data,dict) or str(data.get('shortcode'))!=job['source_id']:raise ValueError('Matching Workable public job was absent.')
    result=normalize(job['source'],job['company'],data,verified=True)
    if not result or result.get('needs_details'):raise ValueError('Workable job is closed, internal or has no public description.')
    job.update(result);return job
