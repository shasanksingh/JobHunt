"""Bounded public HTML reads and evidence-based job-detail extraction."""
import json, re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from . import enterprise, public_sources

def safe_url(url, base):
    value=urljoin(base,url or '')
    p=urlsplit(value);allowed=urlsplit(base)
    if p.scheme!='https' or p.hostname!=allowed.hostname or p.username or p.password or p.port not in (None,443):
        raise ValueError('Unexpected employer URL host.')
    return value

async def page(client,url,base,params=None):
    url=safe_url(url,base)
    for _ in range(4):
        async with client.stream('GET',url,params=params,follow_redirects=False) as response:
            if response.is_redirect:
                url=safe_url(response.headers.get('location',''),base);params=None;continue
            response.raise_for_status();chunks=[];size=0
            async for chunk in response.aiter_bytes():
                size+=len(chunk)
                if size>4*1024*1024:raise ValueError('Employer page exceeded the size limit.')
                chunks.append(chunk)
            return b''.join(chunks).decode('utf-8',errors='replace')
    raise ValueError('Employer redirect limit reached.')

class Links(HTMLParser):
    def __init__(self):super().__init__();self.links=[];self.current=None;self.next=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ('a','link') and 'next' in a.get('rel','').split():self.next=a.get('href')
        if tag=='a' and a.get('href'):self.current=[a['href'],[]]
    def handle_data(self,data):
        if self.current:self.current[1].append(data)
    def handle_endtag(self,tag):
        if tag=='a' and self.current:
            self.links.append((self.current[0],' '.join(''.join(self.current[1]).split())));self.current=None

def embedded(html,identity):
    match=re.search(r'<code\b[^>]*\bid=["\']'+re.escape(identity)+r'["\'][^>]*>(.*?)</code>',html,re.S|re.I)
    if not match:raise ValueError('Public employer listing payload was absent.')
    data=json.loads(unescape(match[1]))
    if not isinstance(data,dict):raise ValueError('Unexpected employer listing payload.')
    return data

async def detail(client,job,base):
    from datetime import datetime,timezone
    html=await page(client,job['apply_url'],base)
    rows=enterprise.jsonld_jobs(html,job['source'],job['company'],job['apply_url'])
    if rows:
        expected=urlsplit(job['apply_url']).path.rstrip('/');expected_id=str(job.get('source_id','')).strip();is_url_id=expected_id.startswith('https://')
        def matches(r):
            exp_id=str(r.get('_explicit_id') or '').strip()
            if exp_id and not is_url_id and exp_id!=expected_id:return False
            if r.get('_explicit_url'):
                p=urlsplit(r['apply_url']).path.rstrip('/')
                if p==expected or p.startswith(expected+'-') or p.startswith(expected+'/'):return True
                if expected_id and not is_url_id:
                    return exp_id==expected_id or any(seg==expected_id or seg.startswith(expected_id+'-') for seg in p.split('/'))
                return False
            if exp_id:return not is_url_id and exp_id==expected_id
            return len(rows)==1
        exact=[r for r in rows if matches(r)]
        row=exact[0] if exact else None
        if not row or not row.get('description'):raise ValueError('Matching employer job description was absent.')
        if row.get('_closed'):raise ValueError('Employer posting is closed or expired.')
        safe_url(row['apply_url'],base)
        # Keep the actual listing link and requisition identity even if JSON-LD has a numeric identifier object.
        job.update({k:v for k,v in row.items() if k not in ('id','source_id','source','apply_url','_explicit_url','_explicit_id','_closed')})
    else:
        from .parsing import experience,skills_in
        metadata=public_sources.Microdata();metadata.feed(html);body=''.join(metadata.parts).strip()
        if not body:raise ValueError('Public job description was absent.')
        job.update(description=body[:40000],skills=skills_in(body),experience=experience(body),published_at=public_sources.publication(metadata.meta.get('datePosted')),valid_through=public_sources.publication(metadata.meta.get('validThrough')))
        location=', '.join(metadata.meta.get(k,'') for k in ('addressLocality','addressRegion','addressCountry') if metadata.meta.get(k))
        if location:job['location']=location
    if job.get('valid_through'):
        from .matching import parse_time
        vt=parse_time(job['valid_through'])
        if vt and vt<datetime.now(timezone.utc):raise ValueError('Employer posting has expired.')
    job['date_basis']='Employer JobPosting datePosted; creation/update timestamps are not publication.'
    job['needs_details']=False
    return job
