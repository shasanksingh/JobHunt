"""Observed Avature public career pages; no private endpoint or guessed tenant."""
import re
from datetime import datetime,timezone
from urllib.parse import urlsplit,urljoin
from . import enterprise,portal_support as portal

PORTALS={'avature:siemens':('Siemens','https://jobs.siemens.com','/en_US/externaljobs/SearchJobs/')}

async def fetch(client,key,filters):
    company,base,path=PORTALS[key];jobs={};seen=set();pages=0;next_url=None;notices=[]
    inventory=bool(getattr(filters,'inventory',False));checkpoint=getattr(filters,'checkpoint',None)
    url=portal.safe_url(checkpoint['next_url'],base) if inventory and checkpoint else base+path
    params=None if checkpoint else {'search':enterprise.search_term(filters)}
    while True:
        html=await portal.page(client,url,base,params=params);params=None;links=portal.Links();links.feed(html);pages+=1
        for href,title in links.links:
            full=urljoin(base,href);parts=urlsplit(full)
            identity=re.fullmatch(r'/en_US/externaljobs/JobDetail/(\d+)',parts.path)
            if parts.hostname!=urlsplit(base).hostname or not identity or not title or title.lower()=='learn more':continue
            jobs[identity[1]]=enterprise.generic_job(key,company,identity[1],title,'','',full,needs_details=True)
        next_url=links.next or next((h for h,t in links.links if t.strip().lower().startswith('next')),None)
        if not next_url:break
        url=portal.safe_url(next_url,base)
        if url in seen:raise ValueError('Employer pagination repeated.')
        seen.add(url)
        if pages>=5:break
    if next_url:notices.append('Additional public career pages remain; background inventory follows the continuation.')
    return enterprise.Listings(jobs.values(),notices,completeness='partial' if next_url else 'complete',pages_completed=pages,checkpoint={'next_url':url} if inventory and next_url else None)

async def detail(client,job):
    from .sources import plain
    from .parsing import experience,skills_in
    company,base,_=PORTALS[job['source']]
    html=await portal.page(client,job['apply_url'],base)
    rows=enterprise.jsonld_jobs(html,job['source'],company,job['apply_url'])
    if rows:
        data=next((r for r in rows if str(r.get('_explicit_id'))==job['source_id'] or r['title'].casefold()==job['title'].casefold()),None)
        if data is None:raise ValueError('Employer detail identity mismatch.')
        job.update({k:v for k,v in data.items() if k not in ('id','source_id','source')})
    else:
        lines=[x.strip() for x in plain(html).splitlines() if x.strip()]
        if 'Job details' not in lines:raise ValueError('Employer job details absent.')
        lines=lines[lines.index('Job details')+1:]
        if not lines or lines[0].casefold()!=job['title'].casefold():raise ValueError('Employer detail title mismatch.')
        def value(label):
            return lines[lines.index(label)+1] if label in lines and lines.index(label)+1<len(lines) else ''
        if value('Job ID')!=job['source_id']:raise ValueError('Employer detail identifier mismatch.')
        posted=value('Posted since')
        try:job['published_at']=datetime.strptime(posted,'%d-%b-%Y').replace(tzinfo=timezone.utc).isoformat()
        except ValueError:job['published_at']=None
        job['date_precision']='day' if job['published_at'] else None
        start=lines.index('Location(s)')+1 if 'Location(s)' in lines else 0
        if not start:raise ValueError('Employer job location unavailable.')
        job['location']=lines[start];body='\n'.join(lines[start+1:])
        body=re.split(r'\n(?:Skip video slider|Share|Similar jobs)\n',body)[0]
        if len(body)<80:raise ValueError('Employer description incomplete.')
        job['description']=body[:40000];job['experience']=experience(body);job['skills']=skills_in(body)
    job['needs_details']=False
    return job
