"""Public Recruitee and Breezy career feeds, with platform-scoped tenant URLs."""
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit
from . import enterprise, portal_support


def parts(key):
    match=re.fullmatch(r'(recruitee|breezy):([A-Za-z0-9][A-Za-z0-9-]{0,61})',key)
    if not match or match[2].lower() in {'www','api','app','help','support','docs','admin','localhost'}:
        raise ValueError('Use a public Recruitee or Breezy employer career URL.')
    provider,tenant=match.groups()
    return provider,tenant,f'https://{tenant}.{ "recruitee.com" if provider=="recruitee" else "breezy.hr"}'


def published(value):
    from .sources import timestamp
    result=timestamp(value)
    if result:return result
    try:return datetime.strptime(value,'%Y-%m-%d %H:%M:%S UTC').replace(tzinfo=timezone.utc).isoformat()
    except (ValueError,TypeError):return None


def normalize(key,row):
    from .sources import plain,clean_url,NAMES
    provider,tenant,base=parts(key)
    if provider=='recruitee':
        if row.get('status')!='published' or any(str(t.get('name','') if isinstance(t,dict) else t).lower()=='sample' for t in row.get('tags',[])) or re.search(r'\(sample\)',str(row.get('title','')),re.I):return None
        title=row.get('title');identity=str(row.get('id',''))
        if not re.fullmatch(r'\d{1,20}',identity):return None
        url=base+'/o/'+str(row.get('slug',''))
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,240}',str(row.get('slug',''))):return None
        body=plain(row.get('description',''))+'\n'+plain(row.get('requirements',''))
        locs=row.get('locations') or [row]
        locations=[' '.join(str(loc.get(k) or '') for k in ('city','state','country')).strip() for loc in locs if isinstance(loc,dict)]
        location='; '.join(dict.fromkeys(locations)) or str(row.get('location') or '')
        countries={str(loc.get('country_code','')).upper() for loc in locs if isinstance(loc,dict)}
        company=row.get('company_name') or NAMES.get(key,tenant)
        workplace='hybrid' if row.get('hybrid') else 'remote' if row.get('remote') else 'onsite' if row.get('on_site') else 'unspecified'
        job=enterprise.generic_job(key,company,identity,title,location,body,url,published(row.get('published_at')),workplace=workplace,country_code='IN' if 'IN' in countries else str(row.get('country_code') or '').upper(),needs_details=not bool(body.strip()))
        job['valid_through']=published(row.get('close_at'))
        job['date_basis']='Employer published_at; created_at and updated_at are not publication.'
    else:
        if row.get('state') in ('closed','draft','archived') or row.get('status') in ('closed','draft','archived'):return None
        title=row.get('name');identity=str(row.get('id',''))
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',identity):return None
        url=clean_url(row.get('url'))
        if not url:return None
        portal_support.safe_url(url,base)
        if not re.match(r'^/p/'+re.escape(identity)+r'(?:-|$)',urlsplit(url).path):raise ValueError('Breezy posting identity does not match the listing.')
        locs=row.get('locations') or [row.get('location',{})]
        location='; '.join(dict.fromkeys(', '.join(str(loc.get(k) or '') for k in ('city',) if loc.get(k))+(', '+str(loc.get('country',{}).get('name')) if isinstance(loc.get('country'),dict) and loc['country'].get('name') else '') for loc in locs if isinstance(loc,dict)))
        countries={loc.get('country',{}).get('id','') for loc in locs if isinstance(loc,dict) and isinstance(loc.get('country'),dict)}
        loc=row.get('location') or {};remote=loc.get('remote_details',{}).get('value','')
        workplace='hybrid' if remote=='hybrid' else 'remote' if loc.get('is_remote') else 'unspecified'
        company=(row.get('company') or {}).get('name') or NAMES.get(key,tenant)
        job=enterprise.generic_job(key,company,identity,title,location,'',url,published(row.get('published_date')),workplace=workplace,country_code='IN' if 'IN' in countries else next(iter(countries),'') if len(countries)==1 else '',needs_details=True)
        job['date_basis']='Employer public listing published_date; verified against job detail datePosted.'
    if not title:return None
    job['date_precision']='timestamp' if job.get('published_at') else None
    return job


async def fetch(client,key,filters=None):
    from .sources import fetch_json
    provider,tenant,base=parts(key)
    data=await fetch_json(client,base+('/api/offers/' if provider=='recruitee' else '/json'))
    rows=data.get('offers') if isinstance(data,dict) and provider=='recruitee' else data
    if not isinstance(rows,list):raise ValueError('Unexpected public ATS listing schema.')
    if len(rows)>10000:raise ValueError('Public ATS feed exceeds the configured record limit.')
    jobs=[];loss=0
    for row in rows:
        if not isinstance(row,dict):loss+=1;continue
        try:
            job=normalize(key,row)
            if job:jobs.append(job)
        except (TypeError,ValueError,KeyError):loss+=1
    # A bare array has no authoritative total; availability is not proof of completeness.
    notices=['Some public listing records could not be parsed.'] if loss else []
    return enterprise.Listings(jobs,notices,completeness='partial' if loss else 'unknown',pages_completed=1)


async def detail(client,job):
    from .sources import fetch_json
    provider,tenant,base=parts(job['source'])
    if provider=='recruitee':
        data=await fetch_json(client,base+'/api/offers/'+job['source_id'])
        row=data.get('offer') if isinstance(data,dict) else None
        if not isinstance(row,dict) or str(row.get('id'))!=job['source_id']:raise ValueError('Matching public Recruitee job was absent.')
        result=normalize(job['source'],row)
        if not result or result.get('needs_details'):raise ValueError('Recruitee job is closed or public description is absent.')
        job.update(result);return job
    original_date=job.get('published_at')
    await portal_support.detail(client,job,base)
    if not job.get('published_at') and original_date:
        job['published_at']=original_date;job['date_precision']='timestamp'
        job['date_basis']='Employer public listing published_date; job detail gives no datePosted.'
    return job
