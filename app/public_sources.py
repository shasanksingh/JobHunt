"""Public employer posting APIs and career pages. No login or challenge bypass."""
import asyncio,json,re
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin,urlsplit,quote
from xml.etree import ElementTree
from . import enterprise

BOARDS=[('smartrecruiters:Endava','Endava'),('smartrecruiters:Version1','Version 1'),('smartrecruiters:Devoteam','Devoteam'),('smartrecruiters:Eurofins','Eurofins'),('smartrecruiters:Sutherland','Sutherland'),('smartrecruiters:NielsenIQ','NielsenIQ'),('smartrecruiters:Synechron','Synechron'),('smartrecruiters:Nagarro1','Nagarro'),('smartrecruiters:BoschGroup','Bosch Group'),('smartrecruiters:Freshworks','Freshworks'),('smartrecruiters:Experian','Experian'),('smartrecruiters:SopraSteria1','Sopra Steria'),('smartrecruiters:SUSE','SUSE'),('smartrecruiters:Publicis','Publicis Groupe'),('smartrecruiters:Hitachi','Hitachi'),('smartrecruiters:DXC','DXC Technology'),('smartrecruiters:Mimecast','Mimecast'),('smartrecruiters:ThoughtWorks1','Thoughtworks'),('smartrecruiters:Zalando','Zalando'),('smartrecruiters:Booking','Booking.com'),('smartrecruiters:Criteo','Criteo'),('smartrecruiters:EPAM','EPAM Systems'),('smartrecruiters:Expeditors','Expeditors'),('smartrecruiters:accor','Accor'),('successfactors:ey','EY'),('successfactors:capgemini','Capgemini'),('talentbrew:barclays','Barclays'),('greenhouse:gleanwork','Glean'),('lever:zeta','Zeta')]
CAREERS={'successfactors:ey':('EY','https://careers.ey.com','/ey/search/'),'successfactors:capgemini':('Capgemini','https://careers.capgemini.com','/search/'),'successfactors:tcs':('TCS','https://ibegin.tcs.com','/search/'),'successfactors:wipro':('Wipro','https://careers.wipro.com','/search/'),'successfactors:lnt':('L&T','https://careers.larsentoubro.com','/search/'),'successfactors:mindtree':('Mindtree','https://careers.mindtree.com','/search/'),'talentbrew:barclays':('Barclays','https://search.jobs.barclays','/search-jobs/')}
CAREERS['talentbrew:empower']=('Empower','https://jobs.empower.com','/search-jobs')
TALENTBREW_SEARCH={'talentbrew:barclays':'/search-jobs/{term}/22545/1','talentbrew:empower':'/search-jobs/{term}/42743/1'}


def india_scope(filters):
    if not filters or not filters.locations:return False
    from .matching import LOCATION_ALIASES
    places=set(LOCATION_ALIASES['india'])|{'india'}
    return all(x.lower() in places for x in filters.locations)


def publication(value):
    from .sources import timestamp
    found=timestamp(value)
    if found:return found
    for fmt in ['%a %b %d %H:%M:%S UTC %Y','%b %d, %Y','%d %b %Y','%m/%d/%Y']:
        try:return datetime.strptime(value,fmt).replace(tzinfo=timezone.utc).isoformat()
        except (ValueError,TypeError):pass
    try:return parsedate_to_datetime(value).astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError,AttributeError):return None


async def smartrecruiters(client,key,filters):
    from .sources import NAMES
    slug=key.split(':',1)[1];rows=[];notices=[];total=None;pages=0;truncated=False;checkpoint=None
    inventory=bool(getattr(filters,'inventory',False));resume=getattr(filters,'checkpoint',None) if inventory else None
    offset=max(0,int(resume.get('next_offset',0))) if isinstance(resume,dict) else 0
    params={'limit':100,'q':enterprise.search_term(filters)}
    if india_scope(filters):params['country']='in'
    while True:
        params['offset']=offset
        response=await client.get(f'https://api.smartrecruiters.com/v1/companies/{slug}/postings',params=params);response.raise_for_status();data=response.json();batch=data.get('content',[]);pages+=1
        total=data.get('totalFound',total)
        for r in batch:
            if r.get('visibility','PUBLIC')!='PUBLIC':continue
            loc=r.get('location',{});location=loc.get('fullLocation') or ', '.join(str(loc.get(k,'')) for k in ['city','region','country'] if loc.get(k))
            job=enterprise.generic_job(key,r.get('company',{}).get('name') or NAMES.get(key,slug),r['id'],r.get('name',''),location,'',f'https://jobs.smartrecruiters.com/{slug}/{r["id"]}',r.get('releasedDate'),workplace='remote' if loc.get('remote') else 'hybrid' if loc.get('hybrid') else 'unspecified',needs_details=True,country_code=loc.get('country','').upper(),publisher=r.get('creator',{}).get('name',''),requisition_id=r.get('refNumber',''))
            job['date_basis']='employer release date';rows.append(job)
        offset+=len(batch)
        if not batch:
            if total is not None and offset<total:truncated=True;notices.append('Employer returned an empty page before its stated total.')
            break
        if total is not None and offset>=total:break
        if inventory and pages>=5:
            truncated=True;checkpoint={'next_offset':offset};notices.append('Additional public SmartRecruiters pages continue in the background inventory.');break
        if offset>=500 and not inventory:truncated=True;notices.append('Public search reached 500 matching postings; narrow keywords for complete coverage.');break
    return enterprise.Listings(rows,notices,completeness='partial' if truncated or notices else 'complete' if total is not None else 'unknown',authoritative_total=total,pages_completed=pages,truncated=truncated,checkpoint=checkpoint)


async def smart_detail(client,job):
    from .sources import plain,clean_url
    from .parsing import experience,skills_in
    slug=job['source'].split(':',1)[1]
    response=await client.get(f'https://api.smartrecruiters.com/v1/companies/{slug}/postings/{job["source_id"]}');response.raise_for_status();r=response.json()
    sections=r.get('jobAd',{}).get('sections',{})
    body='\n'.join(plain(v.get('text','')) for v in sections.values() if isinstance(v,dict))
    if not body:raise ValueError('Employer did not return public job details.')
    job['description']=body[:40000];job['skills']=skills_in(body);job['experience']=experience(body);job['needs_details']=False
    job['apply_url']=clean_url(r.get('postingUrl') or r.get('applyUrl')) or job['apply_url']
    if r.get('releasedDate'):job['published_at']=publication(r['releasedDate'])
    return job


class Microdata(HTMLParser):
    def __init__(self):super().__init__();self.depth=0;self.parts=[];self.meta={}
    def handle_starttag(self,tag,attrs):
        a=dict(attrs);prop=a.get('itemprop','')
        if a.get('content') and prop:self.meta[prop]=a['content']
        if not self.depth and prop=='description' and tag!='meta':self.depth=1;return
        if self.depth:
            if tag not in ['br','hr','img','input','meta','link','wbr','source']:self.depth+=1
            if tag in ['p','div','li','br','h1','h2','h3']:self.parts.append('\n')
    def handle_endtag(self,tag):
        if self.depth:self.depth-=1
    def handle_data(self,data):
        if self.depth:self.parts.append(data)


async def career_detail(client,job):
    from .sources import plain
    from .parsing import experience,skills_in
    base=CAREERS[job['source']][1]
    if urlsplit(job['apply_url']).hostname!=urlsplit(base).hostname:raise ValueError('Unexpected employer detail host.')
    response=await client.get(job['apply_url']);response.raise_for_status();html=response.text
    parsed=enterprise.jsonld_jobs(html,job['source'],job['company'],job['apply_url'])
    if parsed:
        data=parsed[0];job.update({k:v for k,v in data.items() if k not in ['id','source_id','source']})
    else:
        data=Microdata();data.feed(html);body=''.join(data.parts).strip()
        if not body:raise ValueError('Public job description not found.')
        job['description']=body[:40000];job['skills']=skills_in(body);job['experience']=experience(body)
        job['published_at']=publication(data.meta.get('datePosted'))
        job['valid_through']=publication(data.meta.get('validThrough'))
        loc=', '.join(data.meta.get(k,'') for k in ['addressLocality','addressRegion','addressCountry'] if data.meta.get(k))
        if loc:job['location']=loc
        if data.meta.get('addressCountry'):job['country_code']=data.meta['addressCountry'].upper()
    job['needs_details']=False
    return job


class JobLinks(HTMLParser):
    def __init__(self):super().__init__();self.links={};self.active=None;self.text=[];self.pages=1;self.next_url=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if a.get('data-total-pages'):
            try:self.pages=int(a['data-total-pages'])
            except ValueError:pass
        if tag=='a' and 'next' in a.get('class','').split():self.next_url=a.get('href')
        if tag=='a' and '/job/' in a.get('href','') and '/services/' not in a.get('href',''):
            self.active=a['href'];self.text=[]
    def handle_data(self,text):
        if self.active:self.text.append(text)
    def handle_endtag(self,tag):
        if tag=='a' and self.active:
            title=' '.join(''.join(self.text).split())
            if title:self.links[self.active]=title
            self.active=None


async def career_search(client,key,filters):
    company,base,path=CAREERS[key];term=enterprise.search_term(filters);jobs={};notices=[]
    # Bounded pagination is explicit; detail pages provide authoritative dates, not index dates.
    async def page(number,next_url=None):
        if key.startswith('talentbrew:'):
            url=urljoin(base,unescape(next_url)) if next_url else base+TALENTBREW_SEARCH[key].format(term=quote(term or 'engineer',safe=''));params={}
            if urlsplit(url).hostname!=urlsplit(base).hostname:raise ValueError('Unexpected pagination host.')
        else:
            url=base+path;params={'q':term,'startrow':number*25}
            if india_scope(filters):params['locationsearch']='India'
        r=await client.get(url,params=params,timeout=18);r.raise_for_status();p=JobLinks();p.feed(r.text)
        for href,title in p.links.items():
            url=urljoin(base,unescape(href))
            if urlsplit(url).hostname!=urlsplit(base).hostname:continue
            jobs[url]=enterprise.generic_job(key,company,url,title,'','',url,needs_details=True)
        return len(p.links),p.next_url
    first,next_url=await page(0)
    if first:
        if key.startswith('talentbrew:'):
            for n in range(1,4):
                if not next_url:break
                _,next_url=await page(n,next_url)
        else:
            async def extra(n):
                try:await page(n)
                except Exception:notices.append(f'{company}: one additional page was unavailable; verified pages retained.')
            await asyncio.gather(*(extra(n) for n in range(1,4)))
        notices.append(f'{company}: up to four public search pages checked; further pages may exist.')
    return enterprise.Listings(jobs.values(),notices,completeness='partial' if notices else 'complete',pages_completed=4 if first else 1,truncated=bool(notices))
