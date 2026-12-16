"""Public employer posting APIs and career pages. No login or challenge bypass."""
import asyncio,json,re
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin,urlsplit,quote,urlencode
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
    if str(r.get('id',''))!=str(job['source_id']):raise ValueError('Employer job identifier did not match.')
    if r.get('visibility','PUBLIC')!='PUBLIC' or r.get('active') is False or str(r.get('status','')).lower() in {'closed','inactive','expired','archived'}:raise ValueError('Employer job is not publicly active.')
    from .matching import parse_time
    from datetime import datetime,timezone
    deadline=r.get('validThrough') or r.get('valid_through')
    if deadline and parse_time(deadline) and parse_time(deadline)<datetime.now(timezone.utc):raise ValueError('Employer application deadline has passed.')
    posting=clean_url(r.get('postingUrl'))
    if r.get('postingUrl'):
        actual=urlsplit(posting or '');expected=urlsplit(job['apply_url']);identity=str(job['source_id'])
        parts=actual.path.strip('/').split('/')
        if actual.hostname!=expected.hostname or len(parts)<2 or not (parts[-1]==identity or parts[-1].startswith(identity+'-')):raise ValueError('Employer posting URL did not match the requisition.')
    sections=r.get('jobAd',{}).get('sections',{})
    body='\n'.join(plain(v.get('text','')) for v in sections.values() if isinstance(v,dict)).strip()
    if not body:raise ValueError('Employer did not return public job details.')
    job['description']=body[:40000];job['skills']=skills_in(body);job['experience']=experience(body);job['needs_details']=False
    # Preserve the original public employer URL; an alternate application URL does not establish identity.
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
    from .portal_support import detail
    return await detail(client,job,CAREERS[job['source']][1])


class JobLinks(HTMLParser):
    def __init__(self):super().__init__();self.links={};self.active=None;self.text=[];self.pages=None;self.next_url=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if a.get('data-total-pages'):
            try:self.pages=int(a['data-total-pages'])
            except ValueError:pass
        if tag in ('a','link') and a.get('href') and ('next' in a.get('rel','').split() or re.search(r'(?:^|[-_\s])next(?:$|[-_\s])',a.get('class',''),re.I) or a.get('aria-label','').lower()=='next'):self.next_url=a['href']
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
    from .portal_support import safe_url
    company,base,path=CAREERS[key];term=enterprise.search_term(filters);jobs={};notices=[];pages=0
    inventory=bool(getattr(filters,'inventory',False));resume=getattr(filters,'checkpoint',None) or {} if inventory else {}
    number=max(0,int(resume.get('next_page',0)));next_url=resume.get('next_url');checkpoint=None
    visited=list(resume.get('visited',[]))[-64:];previous=resume.get('signature');comp='unknown'
    for _ in range(5 if inventory else 4):
        if key.startswith('talentbrew:'):
            url=safe_url(unescape(next_url),base) if next_url else base+(TALENTBREW_SEARCH[key].format(term=quote(term,safe='')) if term else path)
            params=None
        else:
            url=base+path;params={'q':term,'startrow':number*25}
            if india_scope(filters):params['locationsearch']='India'
        identity=__import__('hashlib').sha256((url+'?'+urlencode(params or {})).encode()).hexdigest()[:16]
        if identity in visited:
            notices.append('Employer pagination repeated a URL; further pages remain unverified.');comp='partial';break
        try:
            r=await client.get(url,params=params,timeout=18);r.raise_for_status();parser=JobLinks();parser.feed(r.text)
        except Exception:
            if not pages:raise
            notices.append('A later public career page was unavailable; earlier verified pages are retained.')
            checkpoint={'next_page':number,'visited':visited,'signature':previous}
            if key.startswith('talentbrew:'):checkpoint['next_url']=url
            comp='partial';break
        pages+=1
        page_jobs={}
        for href,title in parser.links.items():
            try:target=safe_url(unescape(href),base)
            except ValueError:continue
            page_jobs[target]=enterprise.generic_job(key,company,target,title,'','',target,needs_details=True)
        signature=__import__('hashlib').sha256('\n'.join(sorted(page_jobs)).encode()).hexdigest()[:24]
        if page_jobs and signature==previous:
            notices.append('Employer pagination repeated the same job page; further pages remain unverified.');comp='partial';break
        if not page_jobs and not pages>1 and not re.search(r'no (?:jobs|results|openings)|\b0 (?:jobs|results|openings)',r.text,re.I):
            raise ValueError('Public employer listing markup was absent; zero jobs could not be verified.')
        jobs.update(page_jobs);visited=(visited+[identity])[-64:];previous=signature
        number+=1
        if key.startswith('talentbrew:'):
            next_url=parser.next_url
            more=bool(next_url)
        else:more=bool(page_jobs) and (parser.pages is None or number<parser.pages)
        if not more:comp='complete';checkpoint=None;break
        checkpoint={'next_page':number,'visited':visited,'signature':previous}
        if key.startswith('talentbrew:'):
            try:checkpoint['next_url']=safe_url(unescape(next_url),base)
            except ValueError:
                notices.append('Employer pagination points outside its public host; further pages remain unverified.');checkpoint=None;comp='partial';break
        comp='partial'
    if checkpoint:notices.append('Additional public career pages remain; background inventory retains the continuation.')
    return enterprise.Listings(jobs.values(),notices,completeness=comp,pages_completed=pages,truncated=comp!='complete',checkpoint=checkpoint if inventory else None)
