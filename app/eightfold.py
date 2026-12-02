"""Eightfold public careers/embed and PCSX payloads, observed on the employer pages.

No guessed /api/jobs endpoints. Read server-rendered smartApplyData or verified
PCSX endpoints, follow start offsets, and use employer datePosted / postedTs
(never t_create / t_update / creationTs).
"""
import asyncio,json,re,time
from datetime import datetime,timezone
from urllib.parse import urlsplit
import httpx
from . import enterprise, public_sources, portal_support as portal
from .large_employers import expanded_search,record_variant_progress,variant_deadline

APPLY_API={
    'eightfold:microsoft':('Microsoft','https://apply.careers.microsoft.com'),
    'eightfold:netflix':('Netflix','https://explore.jobs.netflix.net'),
    'eightfold:eightfold':('Eightfold AI','https://app.eightfold.ai'),
    'eightfold:citi':('Citigroup','https://citi.eightfold.ai'),
    'eightfold:morganstanley':('Morgan Stanley','https://morganstanley.eightfold.ai'),
    'eightfold:paypal':('PayPal','https://paypal.eightfold.ai'),
    'eightfold:nvidia':('NVIDIA','https://nvidia.eightfold.ai'),
    'eightfold:qualcomm':('Qualcomm','https://qualcomm.eightfold.ai'),
    'eightfold:micron':('Micron Technology','https://micron.eightfold.ai'),
    'eightfold:netapp':('NetApp','https://netapp.eightfold.ai'),
    'eightfold:lamresearch':('Lam Research','https://careers.lamresearch.com'),
    'eightfold:vodafone':('Vodafone','https://jobs.vodafone.com'),
    'eightfold:eaton':('Eaton','https://eaton.eightfold.ai'),
    'eightfold:astrazeneca':('AstraZeneca','https://astrazeneca.eightfold.ai'),
    'eightfold:bostonscientific':('Boston Scientific','https://bostonscientific.eightfold.ai'),
    'eightfold:deere':('John Deere','https://careers.deere.com'),
    'eightfold:starbucks':('Starbucks','https://starbucks.eightfold.ai'),
    'eightfold:mercadolibre':('Mercado Libre','https://mercadolibre.eightfold.ai'),
    'eightfold:kraftheinz':('Kraft Heinz','https://jobs.kraftheinz.com'),
    'eightfold:elcompanies':('Estee Lauder','https://elcompanies.eightfold.ai'),
    'eightfold:whirlpool':('Whirlpool','https://whirlpool.eightfold.ai'),
    'eightfold:slb':('SLB','https://slb.eightfold.ai'),
}
PCSX_DOMAINS={
    'eightfold:microsoft':'microsoft.com',
    'eightfold:eightfold':'eightfold.ai',
    'eightfold:citi':'citi.com',
    'eightfold:morganstanley':'morganstanley.com',
    'eightfold:paypal':'paypal.com',
    'eightfold:nvidia':'nvidia.com',
    'eightfold:qualcomm':'qualcomm.com',
    'eightfold:micron':'micron.com',
    'eightfold:lamresearch':'lamresearch.com',
    'eightfold:vodafone':'vodafone.com',
    'eightfold:eaton':'eaton.com',
    'eightfold:astrazeneca':'astrazeneca.com',
    'eightfold:bostonscientific':'bostonscientific.com',
    'eightfold:deere':'johndeere.com',
    'eightfold:starbucks':'starbucks.com',
    'eightfold:mercadolibre':'mercadolibre.com',
    'eightfold:kraftheinz':'kraftheinz.com',
    'eightfold:elcompanies':'elcompanies.com',
    'eightfold:whirlpool':'whirlpool.com',
    'eightfold:slb':'slb.com',
}
PCSX_DIRECT={'eightfold:qualcomm'}
PORTALS=APPLY_API
BOARDS=[(k,v[0]) for k,v in APPLY_API.items()]

def validate_key(key):
    if key not in APPLY_API:raise ValueError('Eightfold employer has no verified public portal configuration.')
    return key.split(':',1)[1]

class _PermanentDetailError(ValueError):
    pass

def _format_loc_item(item):
    if isinstance(item,str):return item.strip()
    if isinstance(item,dict):
        for k in ('location','name','formattedAddress','label','address'):
            val=item.get(k)
            if isinstance(val,str) and val.strip():return val.strip()
        parts=[str(item.get(k,'')).strip() for k in ('city','state','region','country') if isinstance(item.get(k),str) and item.get(k).strip()]
        return ', '.join(parts)
    return ''

def _norm_location(raw):
    loc=raw.get('locations') if raw.get('locations') is not None else raw.get('standardizedLocations')
    if loc is None:loc=raw.get('location','')
    items=loc if isinstance(loc,list) else [loc]
    return ', '.join(dict.fromkeys(x for x in (_format_loc_item(item) for item in items) if x))

def _norm_workplace(raw):
    val=raw.get('workLocationOption')
    if val is None:val=raw.get('work_location_option')
    if val is None:val=raw.get('locationFlexibility')
    if val is None:val=raw.get('location_flexibility')
    if isinstance(val,dict):val=val.get('label') or val.get('name') or val.get('value') or ''
    elif isinstance(val,list):val=' '.join(str(x) for x in val if isinstance(x,str))
    text=str(val or '').strip().lower()
    if 'remote' in text:return 'remote'
    if 'hybrid' in text:return 'hybrid'
    if text in {'onsite','on-site','on site','in-office','in office','in_person'}:return 'onsite'
    return 'unspecified'

def _date_info(raw_val):
    if raw_val is None or raw_val=='':return None,None
    if isinstance(raw_val,(int,float)):
        pub=public_sources.publication(raw_val)
        return (pub,'timestamp' if pub else None)
    text=str(raw_val).strip()
    pub=public_sources.publication(text)
    if not pub:return None,None
    is_day=bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{2}/\d{2}/\d{4}',text))
    return pub,('day' if is_day else 'timestamp')

def _is_unavailable(raw):
    if not isinstance(raw,dict):return True
    if raw.get('isPrivate') or raw.get('isPublished') is False or raw.get('isClosed') or raw.get('isExpired'):return True
    status=str(raw.get('status') or raw.get('postingStatus') or '').strip().lower()
    return status in {'closed','inactive','expired','archived','filled','unpublished'}

def _add_rows(jobs,rows,key,company,base,pcsx_domain=None):
    from .sources import plain
    for raw in rows:
        if _is_unavailable(raw):continue
        identity=str(raw.get('id',''));title=raw.get('posting_name') or raw.get('name')
        raw_url=raw.get('canonicalPositionUrl') or raw.get('positionUrl') or ''
        if not identity or not title or not raw_url:continue
        try:url=portal.safe_url(raw_url,base)
        except ValueError:continue
        raw_pub=raw.get('datePosted') if raw.get('datePosted') is not None else raw.get('postedTs')
        published,precision=_date_info(raw_pub)
        created=raw.get('t_create') if raw.get('t_create') is not None else raw.get('creationTs')
        job=enterprise.generic_job(key,company,identity,title,_norm_location(raw),plain(raw.get('job_description') or raw.get('jobDescription') or ''),url,published,workplace=_norm_workplace(raw),needs_details=True,record_created_at=created,date_precision=precision,pcsx_domain=pcsx_domain)
        if raw.get('t_update') is not None:job['updated_at']=public_sources.publication(raw.get('t_update'))
        job['date_basis']='Employer datePosted / postedTs; creation and update timestamps are not publication.'
        jobs[job['id']]=job

async def _search(client,key,filters,term):
    validate_key(key);company,base=APPLY_API[key];jobs={};notices=[];offset=0;domain=PCSX_DOMAINS.get(key);total=None;use_pcsx=key in PCSX_DIRECT;seen_pcsx=set();pages_completed=0;truncated=False
    inventory=bool(getattr(filters,'inventory',False));max_pages=50 if inventory else 15;deadline=variant_deadline()
    if deadline is None and not inventory:deadline=time.monotonic()+12
    if not use_pcsx:
        params={'query':term,'start':0,'sort_by':'timestamp'}
        if public_sources.india_scope(filters):params['location']='India'
        html=await portal.page(client,base+'/careers/embed',base,params)
        data=portal.embedded(html,'smartApplyData');domain=data.get('domain');total=data.get('count')
        if not isinstance(domain,str) or not isinstance(total,int):raise ValueError('Expected Eightfold domain/count fields were absent.')
        rows=data.get('positions')
        if not isinstance(rows,list):raise ValueError('Expected Eightfold positions were absent.')
        _add_rows(jobs,rows,key,company,base)
        pages_completed=1;record_variant_progress(jobs.values())
        use_pcsx=bool(data.get('isPcsEnabled'))
        offset=len(rows)
        if not use_pcsx and (not rows or offset>=total):
            return enterprise.Listings(jobs.values(),notices,completeness='complete',authoritative_total=total,pages_completed=pages_completed,truncated=False)
        if use_pcsx:offset=0;domain=domain or PCSX_DOMAINS.get(key)
    for _ in range(max_pages):
        if not inventory and deadline is not None and time.monotonic()>=deadline and jobs:
            truncated=True;notices.append('Employer search reached its interactive page budget; earlier results retained.');break
        params={'query':term,'start':offset,'sort_by':'timestamp','domain':domain,'num':10}
        if public_sources.india_scope(filters):params['location']='India'
        try:
            endpoint='/api/pcsx/search' if use_pcsx else '/api/apply/v2/jobs'
            payload=json.loads(await portal.page(client,base+endpoint,base,params))
            body=payload.get('data',{}) if use_pcsx else payload
            rows=body.get('positions')
            if not isinstance(rows,list):raise ValueError('Expected Eightfold positions were absent.')
            if total is None or (use_pcsx and isinstance(body.get('count'),int)):total=body.get('count',total)
        except asyncio.CancelledError:raise
        except Exception:
            if not jobs:raise
            truncated=True;notices.append('Some employer pages were unavailable; earlier pages retained.');break
        before=len(jobs);page_ids={str(r.get('id','')) for r in rows if isinstance(r,dict) and r.get('id')}
        _add_rows(jobs,rows,key,company,base,pcsx_domain=domain if use_pcsx else None)
        pages_completed+=1;record_variant_progress(jobs.values())
        offset+=len(rows)
        if not rows or (total is not None and offset>=total):break
        if use_pcsx:
            if page_ids and page_ids<=seen_pcsx:
                truncated=True;notices.append('Employer pagination repeated; coverage is incomplete.');break
            seen_pcsx.update(page_ids)
        elif len(jobs)==before:
            truncated=True;notices.append('Employer pagination repeated; coverage is incomplete.');break
    else:
        truncated=True;notices.append('Employer page limit reached; additional postings may exist.')
    comp='partial' if truncated or notices or (total is not None and offset<total) else 'complete'
    ckpt={'term':term,'next_offset':offset} if comp=='partial' else None
    return enterprise.Listings(jobs.values(),notices,completeness=comp,authoritative_total=total,pages_completed=pages_completed,truncated=truncated or comp=='partial',checkpoint=ckpt)

async def search(client,key,filters):return await expanded_search(client,key,filters,_search)
async def eightfold_detail(client,job):
    validate_key(job['source']);base=APPLY_API[job['source']][1]
    portal.safe_url(job['apply_url'],base)
    pcsx_domain=job.get('pcsx_domain') or PCSX_DOMAINS.get(job['source'])
    if pcsx_domain and str(job.get('source_id','')).isdigit():
        try:
            from .sources import plain
            from .parsing import experience,skills_in
            payload=json.loads(await portal.page(client,base+'/api/pcsx/position_details',base,{'position_id':job['source_id'],'domain':pcsx_domain,'hl':'en'}))
            if not isinstance(payload,dict) or payload.get('status') not in (None,200,'200'):raise ValueError('Unexpected Eightfold detail response status.')
            data=payload.get('data')
            if not isinstance(data,dict):raise ValueError('Expected Eightfold detail payload was absent.')
            returned_id=str(data.get('id',''))
            if returned_id!=str(job['source_id']):raise _PermanentDetailError('Employer returned a mismatched requisition identifier.')
            if _is_unavailable(data):raise _PermanentDetailError('Employer posting is private or closed.')
            valid_through=public_sources.publication(data.get('validThrough') or data.get('expirationDate'))
            if valid_through:
                from .matching import parse_time
                vt=parse_time(valid_through)
                if vt and vt<datetime.now(timezone.utc):raise _PermanentDetailError('Employer posting has expired.')
            body=plain(data.get('jobDescription') or '')
            if body:
                raw_pub=data.get('postedTs') if data.get('postedTs') is not None else data.get('datePosted')
                published,precision=_date_info(raw_pub)
                if not published:published,precision=job.get('published_at'),job.get('date_precision')
                wp=_norm_workplace(data)
                job.update(description=body[:40000],skills=skills_in(body),experience=experience(body),published_at=published,date_precision=precision,valid_through=valid_through or job.get('valid_through'),location=_norm_location(data) or job['location'],workplace=wp if wp!='unspecified' else job.get('workplace','unspecified'),needs_details=False,date_basis='Employer JobPosting datePosted / postedTs; creation and update timestamps are not publication.')
                return job
        except _PermanentDetailError:raise
        except asyncio.CancelledError:raise
        except (httpx.HTTPError,ValueError,TypeError,KeyError):
            pass
    return await portal.detail(client,job,base)
