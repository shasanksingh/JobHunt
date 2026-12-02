"""Conservative public Darwinbox HTML adapter.

Only employer-provided JobPosting data and job links are followed. Tenant names
alone do not prove an accessible feed; unverified portals stay out of defaults.
"""
import re
from urllib.parse import urlsplit
from . import enterprise, portal_support as portal

PORTALS={
    'darwinbox:razorpay':('Razorpay','https://razorpay.darwinbox.in'),
    'darwinbox:bigbasket':('BigBasket','https://bigbasket.darwinbox.in'),
    'darwinbox:meesho':('Meesho','https://meesho.darwinbox.in'),
    'darwinbox:groww':('Groww','https://groww.darwinbox.in'),
    'darwinbox:cred':('CRED','https://cred.darwinbox.in'),
    'darwinbox:zerodha':('Zerodha','https://zerodha.darwinbox.in'),
}
BOARDS=[]  # Candidate tenants are audited explicitly, never presumed live.

def validate_key(key):
    if not re.fullmatch(r'darwinbox:[a-z0-9][a-z0-9-]{0,61}',key) or key.split(':')[1] in ('www','app','api','support','login'):raise ValueError('Unsupported Darwinbox tenant.')
    return key.split(':')[1]

def config(key):
    slug=validate_key(key)
    from .sources import NAMES
    return PORTALS.get(key,(NAMES.get(key,slug),'https://'+slug+'.darwinbox.in'))

async def search(client,key,filters):
    company,base=config(key);url=base+'/ms/candidate/careers';jobs={};notices=[];seen=set()
    for _ in range(50):
        if url in seen:notices.append('Employer pagination repeated; coverage is incomplete.');break
        seen.add(url)
        try:html=await portal.page(client,url,base)
        except Exception:
            if not jobs:raise
            notices.append('Some employer pages unavailable; earlier listings retained.');break
        for job in enterprise.jsonld_jobs(html,key,company,url):
            try:portal.safe_url(job['apply_url'],base)
            except ValueError:continue
            jobs[job['id']]=job
        links=portal.Links();links.feed(html)
        for href,title in links.links:
            try:link=portal.safe_url(href,base)
            except ValueError:continue
            if not re.fullmatch(r'/ms/candidate/(?:careers/)?(?:job|jobdetails)/[A-Za-z0-9_-]+/?',urlsplit(link).path):continue
            identity=urlsplit(link).path.rstrip('/').rsplit('/',1)[-1]
            job=enterprise.generic_job(key,company,identity,title,'','',link,needs_details=True);jobs.setdefault(job['id'],job)
        if not links.next:break
        url=portal.safe_url(links.next,base)
    else:notices.append('Employer page limit reached; coverage is incomplete.')
    if not jobs:raise ValueError('Darwinbox public job data unavailable; this tenant requires verification.')
    return enterprise.Listings(jobs.values(),notices)

async def darwinbox_detail(client,job):return await portal.detail(client,job,config(job['source'])[1])
