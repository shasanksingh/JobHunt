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
    queries=[f'{role} {region} {company} site:{domain}' for domain in
             ['boards.greenhouse.io','job-boards.greenhouse.io','jobs.ashbyhq.com','myworkdayjobs.com','jobs.lever.co','jobs.smartrecruiters.com','keka.com','darwinbox.in','icims.com','eightfold.ai','careers.microsoft.com','jobs.netflix.com','amazon.jobs']]
    queries += [f'{role} {region} {company} site:{host}' for host in hints[:3]]
    found={};notices=[];limit=asyncio.Semaphore(3)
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
    return list(found)[:30],list(dict.fromkeys(notices))
