"""Public iCIMS career HTML, job links and rel=next pagination."""
import re
from urllib.parse import urlsplit
from . import enterprise, portal_support as portal
from .large_employers import expanded_search

ATTRACT={
    'icims:india-appliedsystems':('Applied Systems','https://india-appliedsystems.icims.com'),
    'icims:careers-ideagenen':('Ideagen','https://careers-ideagenen.icims.com'),
    'icims:careers-healthedge':('HealthEdge','https://careers-healthedge.icims.com'),
    'icims:careers-rws':('RWS','https://careers-rws.icims.com'),
    'icims:careers-hyland':('Hyland','https://careers-hyland.icims.com'),
}
PORTALS=ATTRACT
BOARDS=[(k,v[0]) for k,v in ATTRACT.items()]

def validate_key(key):
    if not re.fullmatch(r'icims:(?:careers-[a-z0-9-]+|india-[a-z0-9-]+|jobs-[a-z0-9-]+|globalcareers-[a-z0-9-]+)',key):raise ValueError('Use a public employer iCIMS career portal.')
    return key.split(':',1)[1]

def config(key):
    slug=validate_key(key)
    from .sources import NAMES
    return ATTRACT.get(key,(NAMES.get(key,slug),'https://'+slug+'.icims.com'))

async def _search(client,key,filters,term):
    company,base=config(key);url=base+'/jobs/search';params={'ss':'1','in_iframe':'1','searchKeyword':term};jobs={};notices=[];seen=set()
    for _ in range(50):
        if url in seen:notices.append('Employer pagination repeated; additional openings may be missing.');break
        seen.add(url)
        try:
            html=await portal.page(client,url,base,params);links=portal.Links();links.feed(html)
            if 'icims' not in html.lower():raise ValueError('iCIMS search page was not recognized.')
        except Exception:
            if not jobs:raise
            notices.append('Some employer pages unavailable; earlier listings retained.');break
        before=len(jobs)
        for href,title in links.links:
            try:link=portal.safe_url(href,base)
            except ValueError:continue
            m=re.fullmatch(r'/jobs/(\d+)/[^/]+/job/?',urlsplit(link).path)
            if not m:continue
            identity=m[1]
            # Do not merge jobs using the trailing word "job" as their ID.
            jobs[identity]=enterprise.generic_job(key,company,identity,title,'','',link,needs_details=True)
        if links.next:
            url=portal.safe_url(links.next,base);params=None
            if len(jobs)==before:notices.append('Employer pagination did not advance.');break
        else:
            if not jobs and not re.search(r'no (?:matching |current |available )?(?:jobs|positions|results)|0 (?:jobs|results)',html,re.I):raise ValueError('No recognizable public job listings or empty-state evidence.')
            break
    else:notices.append('Employer pagination limit reached; additional jobs may exist.')
    truncated=bool(notices)
    return enterprise.Listings(jobs.values(),notices,completeness='partial' if truncated else 'complete',pages_completed=len(seen),truncated=truncated)

async def search(client,key,filters):return await expanded_search(client,key,filters,_search)
async def icims_detail(client,job):return await portal.detail(client,job,config(job['source'])[1])
