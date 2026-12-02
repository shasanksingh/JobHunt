"""Public, employer-linked Zoho careers pages. No candidate/login endpoints."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import quote
from . import enterprise,portal_support

BOARDS={'zoho:execo':('Execo','https://execo.zohorecruit.com','Careers','https://www.execo.com/careers')}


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


def job_record(key,row):
    from .sources import plain
    company,base,site,_=BOARDS[key]
    identity=str(row.get('id',''));title=row.get('Posting_Title') or row.get('Job_Opening_Name')
    if not re.fullmatch(r'\d{8,30}',identity) or not title:return None
    if row.get('Publish') is not True or row.get('Is_Locked') is True:return None
    if str(row.get('Opportunity_Type','')).casefold() not in ('active job opening','active','open'):return None
    body=plain(row.get('Job_Description') or '')
    location=', '.join(str(row[k]) for k in ('City','State','Country') if row.get(k) and row[k]!='N/A')
    slug=re.sub(r'[^\w]+','-',title).strip('-')
    url=base+'/jobs/'+quote(site)+'/'+identity+'/'+quote(slug)+'?source=CareerSite'
    setup=str(row.get('Work_Setup') or '').lower()
    workplace='remote' if row.get('Remote_Job') else 'hybrid' if 'hybrid' in setup else 'onsite' if 'office' in setup or 'site' in setup else 'unspecified'
    job=enterprise.generic_job(key,company,identity,title,location,body,url,row.get('Date_Opened'),workplace=workplace,
        country_code='IN' if row.get('Country')=='India' else '',needs_details=not bool(body),date_precision='day')
    job['date_basis']='Employer careers page Posted on (Date Opened), day precision; exact publication time unavailable.'
    return job


async def fetch(client,key,filters):
    if key not in BOARDS:raise ValueError('Zoho employer must be verified before connecting.')
    _,base,site,_=BOARDS[key]
    html=await portal_support.page(client,base+'/jobs/'+quote(site),base)
    rows,meta=payload(html);jobs=[]
    for row in rows:
        job=job_record(key,row)
        if job:jobs.append(job)
    # Public SSR data has no authoritative pagination total; do not claim complete coverage.
    return enterprise.Listings(jobs,completeness='unknown',pages_completed=1)


async def detail(client,job):
    if job['source'] not in BOARDS:raise ValueError('Zoho employer must be verified before connecting.')
    base=BOARDS[job['source']][1]
    html=await portal_support.page(client,job['apply_url'],base)
    rows,_=payload(html)
    found=next((row for row in rows if str(row.get('id'))==str(job['source_id'])),None)
    result=job_record(job['source'],found) if found else None
    if not result or result.get('needs_details'):raise ValueError('Matching active Zoho job details were absent.')
    job.update(result)
    return job
