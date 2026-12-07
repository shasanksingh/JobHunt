"""Public, employer-linked Zoho careers pages. No candidate/login endpoints."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import quote, urlsplit
from . import enterprise,portal_support

BOARDS={'zoho:execo':('Execo','https://execo.zohorecruit.com','Careers','https://www.execo.com/careers')}


def parts(key):
    if key in BOARDS:return BOARDS[key]
    match=re.fullmatch(r'zoho:([a-zA-Z0-9][a-zA-Z0-9-]{0,61}):(com|in|eu|com\.au|com\.cn|jp|ca|sa):([A-Za-z0-9_-]{1,80})',key)
    if not match or match[1].lower() in {'www','api','app','help','support','accounts','admin'}:
        raise ValueError('Use a supported public Zoho careers URL.')
    tenant,region,site=match.groups()
    return tenant.replace('-',' ').title(),f'https://{tenant}.zohorecruit.{region}',site,''


def source_from_url(value):
    u=urlsplit(value);host=(u.hostname or '').lower()
    if u.scheme!='https' or u.username or u.password or u.port not in (None,443):return None
    for key,(_,base,site,_) in BOARDS.items():
        if host==urlsplit(base).hostname and (u.path=='/jobs' or u.path.startswith('/jobs/'+site)):return key
    match=re.fullmatch(r'([a-z0-9][a-z0-9-]{0,61})\.zohorecruit\.(com|in|eu|com\.au|com\.cn|jp|ca|sa)',host)
    path=[p for p in u.path.split('/') if p]
    if not match or not path or path[0]!='jobs':return None
    # /jobs itself is a real board entry point on some tenants.
    site=path[1] if len(path)>1 else '_root'
    key=f'zoho:{match[1]}:{match[2]}:{site}'
    try:parts(key)
    except ValueError:return None
    return key


class Inputs(HTMLParser):
    def __init__(self):super().__init__();self.values={}
    def handle_starttag(self,tag,attrs):
        data=dict(attrs)
        if tag=='input' and data.get('id') in ('jobs','meta'):
            self.values[data['id']]=json.loads(data.get('value','null'))


def js_string(value):
    def replace(match):
        code=match[1]
        if code.startswith(('x','u')) and len(code) in (3,5):return chr(int(code[1:],16))
        return {'n':'\n','r':'\r','t':'\t','b':'\b','f':'\f'}.get(code,code)
    return re.sub(r'\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)',replace,value)


def payload(html):
    parsed=Inputs();parsed.feed(html)
    if isinstance(parsed.values.get('jobs'),list):return parsed.values['jobs'],parsed.values.get('meta') or {}
    jobs=re.search(r"\bjobs\s*=\s*JSON\.parse\('((?:\\.|[^'\\])*)'\)",html,re.S)
    if not jobs:raise ValueError('Public Zoho job payload was absent.')
    data=json.loads(js_string(jobs[1]))
    if not isinstance(data,list):raise ValueError('Unexpected public Zoho listing schema.')
    return data,{}


def canonical_site(html):
    # Public SSR root pages can contain only summaries; their published configuration names the detail site.
    for match in re.finditer(r"\bclientSessionData\s*=\s*",html):
        try:data=json.JSONDecoder().raw_decode(html[match.end():])[0]
        except ValueError:continue
        site=data.get('page_name') if isinstance(data,dict) else None
        if isinstance(site,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}',site):return site
    return None


def job_record(key,row,*,site_override=None):
    from .sources import plain
    company,base,site,_=parts(key)
    if site_override:site=site_override
    identity=str(row.get('id',''));title=row.get('Posting_Title') or row.get('Job_Opening_Name')
    if not re.fullmatch(r'\d{8,30}',identity) or not title:return None
    if row.get('Publish') is not True or row.get('Is_Locked') is True:return None
    if row.get('Opportunity_Type') and str(row['Opportunity_Type']).casefold() not in ('active job opening','active','open'):return None
    if str(row.get('Job_Opening_Status','')).casefold() in ('filled','closed','cancelled','on hold','inactive'):return None
    body=plain(row.get('Job_Description') or '')
    has_body=bool(body.strip())
    if row.get('Work_Experience'):body+='\nEmployer work experience requirement: '+str(row['Work_Experience'])
    location=', '.join(str(row[k]) for k in ('City','State','Country') if row.get(k) and row[k]!='N/A')
    slug=re.sub(r'[^\w]+','-',title).strip('-')
    url=base+'/jobs/'+('' if site=='_root' else quote(site)+'/')+identity+'/'+quote(slug)+'?source=CareerSite'
    setup=str(row.get('Work_Setup') or '').lower()
    workplace='remote' if row.get('Remote_Job') is True else 'hybrid' if 'hybrid' in setup else 'onsite' if 'office' in setup or 'site' in setup else 'unspecified'
    job=enterprise.generic_job(key,company,identity,title,location,body,url,row.get('Date_Opened'),workplace=workplace,
        country_code='IN' if row.get('Country')=='India' else '',needs_details=not has_body,date_precision='day')
    if site_override:job['portal_site']=site_override
    job['date_basis']='Employer careers page Posted on (Date Opened), day precision; exact publication time unavailable.'
    return job


async def fetch(client,key,filters):
    _,base,site,_=parts(key)
    html=await portal_support.page(client,base+'/jobs'+('' if site=='_root' else '/'+quote(site)),base)
    portal_site=canonical_site(html) if site=='_root' else None
    if portal_site:
        html=await portal_support.page(client,base+'/jobs/'+quote(portal_site),base)
    rows,meta=payload(html);jobs=[]
    for row in rows:
        job=job_record(key,row,site_override=portal_site)
        if job:
            company=(meta.get('org_info') or {}).get('company_name')
            if company:job['company']=str(company)[:180]
            jobs.append(job)
    # Public SSR data has no authoritative pagination total; do not claim complete coverage.
    return enterprise.Listings(jobs,completeness='unknown',pages_completed=1)


async def detail(client,job):
    base=parts(job['source'])[1]
    html=await portal_support.page(client,job['apply_url'],base)
    rows,meta=payload(html)
    found=next((row for row in rows if str(row.get('id'))==str(job['source_id'])),None)
    result=job_record(job['source'],found,site_override=job.get('portal_site')) if found else None
    if not result or result.get('needs_details'):raise ValueError('Matching active Zoho job details were absent.')
    result['company']=(meta.get('org_info') or {}).get('company_name') or job['company']
    job.update(result)
    return job
