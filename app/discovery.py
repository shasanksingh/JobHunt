"""Discover publicly indexed employer boards; search snippets are never job evidence."""
import asyncio
from urllib.parse import urlsplit
from xml.etree import ElementTree
from . import enterprise,sources


async def discover(client,filters):
    role=' OR '.join(filters.roles[:2]) or 'jobs'
    region=' '.join(filters.locations[:2])
    company=' '.join(filters.companies[:3])
    if filters.companies:
        import json
        from pathlib import Path
        candidates=json.loads((Path(__file__).resolve().parents[1]/'data/employers.json').read_text(encoding='utf-8'))['employers']
        hints=[r['career_host'] for r in candidates if r['career_host'] and any(c.lower() in r['name'].lower() for c in filters.companies)]
    else:hints=[]
    domains=['boards.greenhouse.io','job-boards.greenhouse.io','jobs.ashbyhq.com','myworkdayjobs.com','jobs.lever.co','jobs.smartrecruiters.com','careers.smartrecruiters.com','keka.com','darwinbox.in','icims.com','eightfold.ai','careers.microsoft.com','jobs.netflix.com','amazon.jobs','zohorecruit.com','zohorecruit.in','zohorecruit.eu','recruitee.com','breezy.hr','ats.rippling.com','oraclecloud.com','successfactors.com','apply.workable.com']
    queries=[f'{role} {region} {company} ('+' OR '.join('site:'+d for d in domains[i:i+3])+')' for i in range(0,len(domains),3)]
    queries += [f'{role} {region} {company} site:{host}' for host in hints[:3]]
    found={};notices=[];limit=asyncio.Semaphore(4)
    async def query(text):
        async with limit:
            try:
                response=await client.get('https://www.bing.com/search',params={'q':text,'format':'rss'},headers={'Accept':'application/rss+xml'})
                response.raise_for_status()
                if len(response.content)>1024*1024:raise ValueError('Oversized discovery response')
                root=ElementTree.fromstring(response.content)
                for item in root.findall('.//item'):
                    link=item.findtext('link') or ''
                    key=enterprise.source_from_url(link)
                    if not key:continue
                    try:sources.validate_source(key)
                    except ValueError:continue
                    found[key]=sources.NAMES.get(key,key.split(':')[1].replace('-',' ').title())
            except Exception:
                notices.append('One public-index lookup was unavailable; connected employer boards still run.')
    import os
    brave=os.environ.get('BRAVE_SEARCH_API_KEY','').strip()
    if brave:
        try:
            response=await client.get('https://api.search.brave.com/res/v1/web/search',params={'q':f'{role} jobs {region} {company}','count':20},headers={'X-Subscription-Token':brave})
            response.raise_for_status()
            for item in response.json().get('web',{}).get('results',[]):
                key=enterprise.source_from_url(item.get('url',''))
                if key:sources.validate_source(key);found[key]=sources.NAMES.get(key,key.split(':')[1])
        except Exception:notices.append('Configured web discovery was unavailable; public employer feeds still run.')
    await asyncio.gather(*(query(q) for q in queries))
    return list(found)[:120],list(dict.fromkeys(notices))


async def verify_candidate(client,key):
    """A search result is only a candidate; enable it after public listing/detail checks."""
    import copy
    from datetime import datetime,timezone
    from .models import Filters
    sources.validate_source(key)
    jobs=await asyncio.wait_for(sources.fetch_board(client,key,Filters(roles=[],locations=[])),40)
    if not jobs:raise ValueError('No active public job postings were observed.')
    sample=copy.deepcopy(next((j for j in jobs if j.get('description') and not j.get('needs_details')),jobs[0]))
    if sample.get('needs_details') or (key.startswith('greenhouse:') and not sample.get('published_at')):
        await asyncio.wait_for(sources.enrich_date(client,sample),12)
    if sample.get('needs_details') or not sample.get('description') or not sample.get('apply_url'):
        raise ValueError('Public job detail evidence is incomplete.')
    now=datetime.now(timezone.utc).isoformat()
    report={'id':key,'name':sample['company'],'active':True,'status':'verified','previously_configured':False,
            'verified_at':now,'last_verified_at':now,'last_attempt_at':now,'identity_verified':True,
            'listing_detail_verified':True,'public_jobs_observed':len(jobs),'observed_count':len(jobs),
            'crawl_completeness':getattr(jobs,'completeness','unknown'),
            'authoritative_total':getattr(jobs,'authoritative_total',None),'failure_category':None,
            'publication_date_available':any(bool(j.get('published_at')) for j in jobs) or bool(sample.get('published_at')),
            'evidence_url':sample['apply_url'],'notices':list(getattr(jobs,'notices',[])),
            'markets':sorted({j['country_code'] for j in jobs if j.get('country_code')}),
            'reason':'Public career feed and sample job detail checked; completeness tracked separately.'}
    # Preserve verified sample details for indexing without mutating listing identity.
    for index,job in enumerate(jobs):
        if job['id']==sample['id']:jobs[index]=sample;break
    return report,jobs


def connect_verified(report):
    from . import db,employers
    import time
    key=report['id'];sources.validate_source(key)
    if not report.get('active') or not report.get('listing_detail_verified') or not report.get('evidence_url'):
        raise ValueError('A public listing/detail verification is required before connection.')
    db.execute('INSERT INTO employer_connections(source_key,company,career_url,created) VALUES(?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET company=excluded.company,career_url=excluded.career_url',(key,report['name'],report['evidence_url'],time.time()))
    sources.NAMES[key]=report['name']
    sources.MARKETS[key]=report.get('markets',[])
    employers.record(key,report['observed_count'],completeness=report['crawl_completeness'],authoritative_total=report.get('authoritative_total'),pub_available=report.get('publication_date_available'),identity_verified=True,listing_detail_verified=True,notices=report.get('notices',[]))
