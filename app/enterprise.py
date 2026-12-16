"""Public career adapters. Interactive/blocked portals are reported, never bypassed."""
from datetime import datetime,timezone
import hashlib,json,re
from urllib.parse import quote,urljoin,urlsplit
import httpx

PORTALS={
 'career:infosys':('Infosys','https://digitalcareers.infosys.com/'),
 'career:hcltech':('HCLTech','https://careers.hcltech.com/search/'),
 'career:tcs':('TCS','https://ibegin.tcsapps.com/candidate/'),
}
WORKDAY=[
 ('workday:amadeus:wd502:jobs','Amadeus'),
 ('workday:condenast:wd115:CondeCareers','Conde Nast'),
 ('workday:comcast:wd115:Comcast_Careers','Comcast'),
 ('workday:accenture:wd103:AccentureCareers','Accenture'),
 ('workday:adobe:wd5:external_experienced','Adobe'),
 ('workday:salesforce:wd12:External_Career_Site','Salesforce'),
 ('workday:dell:wd1:External','Dell'),
 ('workday:walmart:wd5:WalmartExternal','Walmart'),
 ('workday:cognizant:wd3:Cognizant_Careers','Cognizant'),
 ('workday:visa:wd5:jobs','Visa'),
 ('workday:mastercard:wd1:Careers','Mastercard'),
 ('workday:deloitte:wd1:Careers','Deloitte'),
 ('workday:ibm:wd1:IBMCareers','IBM'),
 ('workday:kpmg:wd3:ExternalCareers','KPMG'),
 ('workday:wellsfargo:wd5:WellsFargoJobs','Wells Fargo'),
 ('workday:capitalone:wd1:Capital_One','Capital One'),
 ('workday:goldmansachs:wd1:GoldmanSachsCareers','Goldman Sachs'),
 ('workday:uber:wd5:Uber_Careers','Uber'),
 ('workday:spotify:wd5:Spotify','Spotify'),
 ('workday:netflix:wd5:External_Site','Netflix'),
 ('workday:zoom:wd5:Zoom','Zoom'),
 ('workday:doordash:wd5:DoorDash','DoorDash'),
 ('workday:snap:wd5:Snap','Snap'),
 ('workday:block:wd1:Block','Block'),
 ('workday:intuit:wd5:Intuit_Careers','Intuit'),
 ('workday:vmware:wd1:External','VMware'),
 ('workday:servicenow:wd1:ServiceNow','ServiceNow'),
 ('workday:paloaltonetworks:wd5:External_Career_Site','Palo Alto Networks'),
 ('workday:crowdstrike:wd5:External','CrowdStrike'),
 ('workday:zscaler:wd5:Zscaler','Zscaler'),
 ('workday:siemens:wd3:ExternalCareer','Siemens'),
 ('workday:philips:wd3:PhilipsCareers','Philips'),
 ('workday:qualcomm:wd5:External','Qualcomm'),
 ('workday:nvidia:wd5:NVIDIAExternalCareerSite','NVIDIA'),
 ('workday:broadcom:wd1:External','Broadcom'),
 ('workday:micron:wd5:ExternalCareerSite','Micron Technology'),
 ('workday:hpe:wd5:ExternalCareerSite','Hewlett Packard Enterprise'),
 ('workday:genpact:wd3:ExternalCareers','Genpact'),
 ('workday:wipro:wd5:ExternalCareerSite','Wipro'),
 ('workday:techmahindra:wd5:ExternalSite','Tech Mahindra'),
 ('workday:ltimindtree:wd3:LTIMindtreeCareers','LTIMindtree'),
 ('workday:mphasis:wd3:External','Mphasis'),
 ('workday:hexaware:wd3:ExternalCareer','Hexaware'),
 ('workday:persistent:wd3:PersistentCareers','Persistent Systems'),
 ('workday:coforge:wd3:ExternalCareer','Coforge'),
 ('workday:landt:wd3:LTCareers','L&T Technology Services'),
 ('workday:jpmorganchase:wd1:JPMC_Careers','JPMorgan Chase'),
 ('workday:citi:wd5:citi_careers','Citigroup'),
 ('workday:morganstanley:wd5:ExternalCareerSite','Morgan Stanley'),
 ('workday:barclays:wd3:BarclaysCareers','Barclays'),
 ('workday:ubs:wd3:UBSCareers','UBS'),
 ('workday:deutschebank:wd3:ExternalCareerSite','Deutsche Bank'),
 ('workday:standardchartered:wd3:ExternalCareers','Standard Chartered'),
 ('workday:bnpparibas:wd3:ExternalCareerSite','BNP Paribas'),
 ('workday:societe-generale:wd3:ExternalCareerSite','Societe Generale'),
 ('workday:cocacola:wd1:ExternalCareerSite','Coca-Cola'),
 ('workday:pepsi:wd1:PepsiCo','PepsiCo'),
 ('workday:unilever:wd3:ExternalCareerSite','Unilever'),
 ('workday:nestle:wd3:ExternalCareerSite','Nestle'),
 ('workday:pg:wd5:ExternalCareerSite','Procter & Gamble'),
 ('workday:fedex:wd5:FedExCareers','FedEx'),
 ('workday:ups:wd5:ExternalCareerSite','UPS'),
 ('workday:target:wd5:ExternalCareerSite','Target'),
 ('workday:homedepot:wd5:ExternalCareerSite','Home Depot'),
 ('workday:lowes:wd5:LowesExternalCareerSite','Lowes'),
]


class Listings(list):
    def __init__(self,values=(),notices=(),*,completeness='unknown',authoritative_total=None,pages_completed=None,truncated=False,checkpoint=None):
        super().__init__(values)
        self.notices=list(notices)
        self.completeness=completeness
        self.authoritative_total=authoritative_total
        self.pages_completed=pages_completed
        self.truncated=bool(truncated or completeness=='partial')
        self.checkpoint=checkpoint


def workday_parts(key):
    match=re.fullmatch(r'workday:([a-zA-Z0-9-]{1,70}):(wd\d{1,3}):([A-Za-z0-9_-]{1,100})',key)
    if not match:raise ValueError('Use a supported Workday career URL or workday:company:wd5:site.')
    tenant,cluster,site=match.groups()
    return tenant,cluster,site,f'https://{tenant}.{cluster}.myworkdayjobs.com'


def source_from_url(value):
    from . import zoho,public_ats
    u=urlsplit(value.strip());host=(u.hostname or '').lower();parts=[p for p in u.path.split('/') if p]
    if u.scheme!='https' or u.username or u.password or u.port not in (None,443):return None
    from . import workable
    if host=='apply.workable.com' and parts and parts[0] not in ('j','api'):
        key='workable:'+parts[0]
        try:workable.tenant(key);return key
        except ValueError:return None
    workable_host=re.fullmatch(r'([a-z0-9][a-z0-9-]{0,61})\.workable\.com',host)
    if workable_host:
        key='workable:'+workable_host[1]
        try:workable.tenant(key);return key
        except ValueError:return None
    zoho_key=zoho.source_from_url(value)
    if zoho_key:return zoho_key
    public_match=re.fullmatch(r'([a-z0-9][a-z0-9-]{0,61})\.(recruitee\.com|breezy\.hr)',host)
    if public_match:
        key=('recruitee:' if public_match[2]=='recruitee.com' else 'breezy:')+public_match[1]
        try:public_ats.parts(key);return key
        except ValueError:return None
    match=re.fullmatch(r'([a-z0-9-]+)\.(wd\d{1,3})\.myworkdayjobs\.com',host)
    if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,61}\.keka\.com',host) and host.split('.')[0] not in ['www','app','api','help','support','cdn']:return 'keka:'+host.split('.')[0]
    if host=='careers.bankofamerica.com':return 'bofa:careers'
    if host=='careers.idfcfirst.bank.in':return 'phenom:idfcfirst'
    if host=='portal.careers.hsbc.com':return 'career:hsbc'
    if host in ['ats.rippling.com','ats.us1.rippling.com'] and parts and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}',parts[0]):return 'rippling:'+parts[0]
    # Only observed Eightfold portals; unrelated employer homepages are not feeds.
    from . import eightfold,icims
    for key,(_,base) in eightfold.APPLY_API.items():
        if host==urlsplit(base).hostname:return key
    if host in ['careers.microsoft.com','jobs.careers.microsoft.com']:return 'eightfold:microsoft'
    if host=='jobs.netflix.com':return 'eightfold:netflix'
    if host.endswith('.icims.com'):
        key='icims:'+host[:-len('.icims.com')]
        try:icims.validate_key(key);return key
        except ValueError:pass
    if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,61}\.darwinbox\.in',host):return 'darwinbox:'+host.split('.')[0]
    from . import public_sources,targeted_employers,avature
    for key,(_,base,_) in avature.PORTALS.items():
        if host==urlsplit(base).hostname:return key
    for key,(_,base,_) in public_sources.CAREERS.items():
        if host==urlsplit(base).hostname:return key
    for key,base in targeted_employers.BASE.items():
        if key.startswith('phenom:') and host==urlsplit(base).hostname:return key
    for key,value in __import__('app.large_employers',fromlist=['ORACLE']).ORACLE.items():
        if host in [urlsplit(value[1]).hostname,urlsplit(value[3]).hostname]:return key
    if host in ['www.amazon.jobs','amazon.jobs']:return 'amazon:jobs'
    if match and parts:
        site=parts[1] if re.fullmatch(r'[a-z]{2}-[A-Z]{2}',parts[0]) and len(parts)>1 else parts[0]
        return f'workday:{match[1]}:{match[2]}:{site}'
    if host in ['boards.greenhouse.io','job-boards.greenhouse.io'] and parts:return 'greenhouse:'+parts[0]
    if host in ['careers.smartrecruiters.com','jobs.smartrecruiters.com'] and parts:return 'smartrecruiters:'+parts[0]
    if host in ['jobs.lever.co','jobs.ashbyhq.com'] and parts:return ('lever:' if host=='jobs.lever.co' else 'ashby:')+parts[0]
    return None


def search_term(filters):
    if filters and len(filters.roles)>1:return ''
    words=' '.join(filters.roles).lower() if filters else ''
    if re.search(r'gen\s*ai|generative|\bai\b|llm',words):return 'AI'
    if 'machine learning' in words or 'ml engineer' in words:return 'machine learning'
    return filters.roles[0] if filters and filters.roles else ''


def search_terms(filters):
    term=search_term(filters)
    if term=='AI':return ['AI','LLM','machine learning','Applied Scientist'] if filters.include_related else ['AI','LLM']
    return [term]


def generic_job(key,company,identity,title,location,description,url,published=None,workplace='unspecified',**extra):
    from .sources import clean_url,timestamp
    from .parsing import experience,skills_in
    return dict(id=hashlib.sha256((key+':'+str(identity)).encode()).hexdigest()[:32],source=key,source_id=str(identity),company=company,title=title,location=location,description=description[:40000],apply_url=clean_url(url),published_at=timestamp(published),updated_at=None,workplace=workplace,salary='',skills=skills_in(description),experience=experience(description),date_basis='source publication date',**extra)


def jsonld_jobs(html,key,company,base):
    from .sources import plain
    found=[]
    for block in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',html,re.I|re.S):
        try:data=json.loads(block)
        except (ValueError,TypeError):continue
        pending=data if isinstance(data,list) else [data]
        while pending:
            item=pending.pop()
            if not isinstance(item,dict):continue
            pending.extend(item.get('@graph',[]))
            kind=item.get('@type',[])
            if 'JobPosting' not in (kind if isinstance(kind,list) else [kind]):continue
            raw_url=str(item.get('url') or '').strip();explicit_url=bool(raw_url)
            url=urljoin(base,raw_url or base)
            ident=item.get('identifier')
            if isinstance(ident,dict):explicit_id=str(ident.get('value') or ident.get('propertyID') or '').strip()
            elif ident is not None:explicit_id=str(ident).strip()
            else:explicit_id=''
            closed=str(item.get('jobPostingStatus') or item.get('status') or '').lower() in {'closed','inactive','expired','archived','filled'}
            locations=item.get('jobLocation',[]);locations=locations if isinstance(locations,list) else [locations]
            text=[]
            for loc in locations:
                a=loc.get('address',{}) if isinstance(loc,dict) else {}
                if isinstance(a,str):text.append(a);continue
                text.append(', '.join(str(v.get('name','') if isinstance(v,dict) else v) for k in ['addressLocality','addressRegion','addressCountry'] for v in [a.get(k,'')] if (v.get('name') if isinstance(v,dict) else v)))
            title=item.get('title','');desc=plain(item.get('description',''))
            if not title:continue
            from .public_sources import publication
            found.append(generic_job(key,company,str(explicit_id or url),title,', '.join(text),desc,url,publication(item.get('datePosted')),workplace='remote' if item.get('jobLocationType')=='TELECOMMUTE' else 'unspecified',valid_through=publication(item.get('validThrough')),date_precision='day' if re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(item.get('datePosted',''))) else 'timestamp' if publication(item.get('datePosted')) else None,_explicit_url=explicit_url,_explicit_id=explicit_id,_closed=closed))
    return found


async def workday(client,key,filters=None):
    tenant,cluster,site,base=workday_parts(key);jobs=[];notices=[];total=None;pages=0;truncated=False;seen=set();checkpoint=None
    inventory=bool(getattr(filters,'inventory',False));resume=getattr(filters,'checkpoint',None) if inventory else None
    offset=max(0,int(resume.get('next_offset',0))) if isinstance(resume,dict) else 0
    from .sources import NAMES
    company=NAMES.get(key,tenant)
    while True:
        response=await client.post(f'{base}/wday/cxs/{tenant}/{site}/jobs',json={'appliedFacets':{},'limit':20,'offset':offset,'searchText':search_term(filters)})
        response.raise_for_status();data=response.json();rows=data.get('jobPostings',[]);pages+=1
        total=data.get('total',total)
        page_ids=[]
        for row in rows:
            path=row.get('externalPath','')
            if not path.startswith('/job/') or '..' in path:continue
            page_ids.append(path)
            jobs.append(generic_job(key,company,path,row.get('title',''),row.get('locationsText',''),'',f'{base}/{site}'+path,needs_details=True,detail_path=path))
        if page_ids and all(pid in seen for pid in page_ids):
            truncated=True;notices.append(f'{company}: employer pagination repeated; coverage is incomplete.');break
        seen.update(page_ids)
        offset+=len(rows)
        if not rows:
            if total is not None and offset<total:truncated=True;notices.append('Employer returned an empty page before its stated total.')
            break
        if total is not None and offset>=total:break
        if inventory and pages>=10:
            truncated=True;checkpoint={'next_offset':offset};notices.append('Additional public Workday pages continue in the background inventory.');break
        if offset>=1000 and not inventory:
            truncated=True;notices.append(f'{company}: first {offset} matching listings loaded; narrow your keywords for complete coverage.');break
    return Listings(jobs,notices,completeness='partial' if truncated or notices else 'complete' if total is not None else 'unknown',authoritative_total=total,pages_completed=pages,truncated=truncated,checkpoint=checkpoint)


async def workday_detail(client,job):
    from .sources import plain,timestamp
    from .parsing import experience,skills_in
    tenant,cluster,site,base=workday_parts(job['source'])
    response=await client.get(f'{base}/wday/cxs/{tenant}/{site}'+job['detail_path']);response.raise_for_status();data=response.json().get('jobPostingInfo',{})
    body=plain(data.get('jobDescription','')).strip()
    if not body:raise ValueError('Public Workday job description was absent.')
    if str(data.get('status','')).lower() in {'closed','inactive','expired','archived'} or data.get('isActive') is False:raise ValueError('Employer posting is closed.')
    posted_path=data.get('jobPostingSiteExternalUrl') or data.get('externalUrl')
    if posted_path:
        from .portal_support import safe_url
        actual=safe_url(posted_path,base)
        if re.sub(r'^/[a-z]{2}-[A-Z]{2}/','/',urlsplit(actual).path).rstrip('/')!=re.sub(r'^/[a-z]{2}-[A-Z]{2}/','/',urlsplit(job['apply_url']).path).rstrip('/'):raise ValueError('Workday job identity did not match.')
    job['description']=body[:40000]
    job['published_at']=timestamp(data.get('startDate'))
    job['date_precision']='day' if re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(data.get('startDate',''))) else 'timestamp' if job['published_at'] else None
    places=[data.get('location','')]+[x.get('location','') if isinstance(x,dict) else str(x) for x in data.get('additionalLocations',[])]
    job['location']=', '.join(dict.fromkeys(x for x in places if x)) or job['location']
    job['valid_through']=timestamp(data.get('endDate'))
    from .matching import parse_time
    expiry=parse_time(job.get('valid_through'))
    if expiry and expiry<datetime.now(timezone.utc):raise ValueError('Employer posting has expired.')
    job['skills']=skills_in(job['description']);job['experience']=experience(job['description']);job['needs_details']=False
    if data.get('remoteType'):job['workplace']={'remote':'remote','hybrid':'hybrid','onsite':'onsite'}.get(str(data['remoteType']).lower(),'unspecified')
    return job


async def hcl(client,key,filters):
    from .sources import plain
    import asyncio,math
    jobs={};notices=[];limit=asyncio.Semaphore(3)
    async def page(number):
        async with limit:
            response=await client.post('https://careers.hcltech.com/services/recruiting/v1/jobs',json={'keywords':('GenAI' if filters and any('gen' in x.lower() for x in filters.roles) else search_term(filters)),'locale':'en_US','location':'','pageNumber':number,'sortBy':'recent'})
            response.raise_for_status();return response.json()
    first=await page(0);rows=list(first.get('jobSearchResult',[]));size=max(1,len(rows));total=first.get('totalJobs',0)
    pages=min(40,math.ceil(total/size))
    async def extra(n):
        try:return (await page(n)).get('jobSearchResult',[])
        except Exception:notices.append('HCLTech: one page was unavailable; other pages retained.');return []
    for batch in await asyncio.gather(*(extra(n) for n in range(1,pages))):rows.extend(batch)
    for entry in rows:
        row=entry.get('response',{});title=row.get('unifiedStandardTitle','');identity=str(row.get('id',''))
        if not identity or not title:continue
        url='https://careers.hcltech.com/job/'+quote(title,safe='')+'/'+identity+'-en_US'
        posted=None
        try:posted=datetime.strptime(row.get('unifiedStandardStart',''),'%m/%d/%y').replace(tzinfo=timezone.utc).isoformat()
        except ValueError:pass
        jobs[identity]=generic_job(key,'HCLTech',identity,title,', '.join(filter(None,[row.get('custprimecity',''),', '.join(row.get('custCountryRegion',[]))])),plain(row.get('unifiedStandardDescription','')),url,posted,needs_details=True)
    if len(jobs)<total:notices.append(f'HCLTech: {len(jobs)} of {total} keyword results loaded; coverage is incomplete.')
    truncated=len(jobs)<total or bool(notices)
    return Listings(jobs.values(),notices,completeness='partial' if truncated else 'complete',authoritative_total=total,pages_completed=pages,truncated=truncated)


_INFOSYS_SEARCH=None

async def infosys(client,filters):
    # Read-only search configuration published in the employer's browser bundle.
    # Never log or persist the key. No private career account is accessed.
    global _INFOSYS_SEARCH
    import time
    from .sources import plain
    if not _INFOSYS_SEARCH or _INFOSYS_SEARCH[0]<time.time():
        page=await client.get('https://digitalcareers.infosys.com/infosys/global-careers');page.raise_for_status()
        scripts=re.findall(r'<script[^>]+src=["\']([^"\']+)',page.text,re.I)
        config=None
        for url in scripts:
            parsed=urlsplit(url)
            if parsed.hostname!='d37szssm2oooap.cloudfront.net' or '/assets/infosys/merged/js/' not in parsed.path:continue
            response=await client.get(url);response.raise_for_status()
            key=re.search(r"server:\s*\{\s*apiKey:\s*[\"']([^\"']+)",response.text)
            index=re.search(r"indexName:\s*[\"'](production_Infosys_jobs)[\"']",response.text)
            if key and index:config=(time.time()+3600,key[1],index[1]);break
        if not config:raise ValueError('Infosys public search configuration changed. Open the official career portal.')
        _INFOSYS_SEARCH=config
    _,read_key,index=_INFOSYS_SEARCH
    jobs=[];notices=[];page=1
    truncated=False
    while True:
        response=await client.get(f'https://search.smartdreamers.com/collections/{index}/documents/search',params={'q':search_term(filters) or '*','query_by':'title,reqid','per_page':100,'page':page},headers={'X-TYPESENSE-API-KEY':read_key})
        response.raise_for_status();data=response.json()
        for hit in data.get('hits',[]):
            row=hit.get('document',{})
            def values(field):
                value=row.get(field,[])
                return value if isinstance(value,list) else [str(value)]
            urls=values('redirect_url');url=urls[0] if urls else ''
            parsed=urlsplit(url)
            if parsed.scheme!='https' or parsed.hostname!='digitalcareers.infosys.com':continue
            body=plain('\n'.join(str(x) for field in ['overview','role','summary','required_skills','preferred_skills','primary_skill'] for x in values(field)))
            location=', '.join(dict.fromkeys(str(x) for field in ['work_location','country'] for x in values(field) if x))
            jobs.append(generic_job('career:infosys','Infosys',row.get('id') or row.get('reqid') or url,row.get('title',''),location,body,url))
        if page*100>=data.get('found',0):break
        page+=1
        if page>10:truncated=True;notices.append('Infosys search reached 1,000 listings; narrow keywords for complete coverage.');break
    notices.append('Infosys public results do not provide a verified publication date. Their search-index creation time is not treated as a job posting date; enable unverified dates to include these roles.')
    return Listings(jobs,notices,completeness='partial' if truncated else 'complete',authoritative_total=data.get('found'),pages_completed=page,truncated=truncated)


async def career(client,key,filters=None):
    if key=='career:hcltech':return await hcl(client,key,filters)
    if key=='career:infosys':return await infosys(client,filters)
    company,url=PORTALS[key]
    response=await client.get(url);response.raise_for_status()
    jobs=jsonld_jobs(response.text,key,company,str(response.url))
    if not jobs:raise ValueError(f'{company} requires its interactive career search. Open the official portal; web discovery may find directly indexed job pages.')
    return Listings(jobs)


async def career_detail(client,job):
    from .sources import plain
    from .parsing import experience,skills_in
    allowed={'careers.hcltech.com','digitalcareers.infosys.com','ibegin.tcsapps.com'}
    parsed_url=urlsplit(job['apply_url'])
    if parsed_url.scheme!='https' or parsed_url.hostname not in allowed:raise ValueError('Unexpected career detail host.')
    response=await client.get(job['apply_url']);response.raise_for_status()
    parsed=jsonld_jobs(response.text,job['source'],job['company'],job['apply_url'])
    if parsed:
        result=parsed[0];job.update({k:v for k,v in result.items() if k not in ['id','source_id','source']});job['needs_details']=False
    elif job['source']=='career:hcltech':
        from .public_sources import Microdata,publication
        metadata=Microdata();metadata.feed(response.text)
        if publication(metadata.meta.get('datePosted')):job['published_at']=publication(metadata.meta['datePosted'])
        if publication(metadata.meta.get('validThrough')):job['valid_through']=publication(metadata.meta['validThrough'])
        from html.parser import HTMLParser
        class Description(HTMLParser):
            def __init__(self):super().__init__();self.depth=0;self.parts=[]
            def handle_starttag(self,tag,attrs):
                if not self.depth and dict(attrs).get('itemprop')=='description':self.depth=1;return
                if self.depth:
                    if tag not in ['br','hr','img','input','meta','link','wbr','source']:self.depth+=1
                    if tag in ['div','p','li','br','h2','h3']:self.parts.append('\n')
            def handle_endtag(self,tag):
                if self.depth:self.depth-=1
            def handle_data(self,text):
                if self.depth:self.parts.append(text)
        parser=Description();parser.feed(response.text);body=''.join(parser.parts).strip()
        if body:job['description']=body[:40000];job['skills']=skills_in(body);job['experience']=experience(body);job['needs_details']=False
    return job
