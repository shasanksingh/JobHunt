"""Search the public index only. This path never calls a job portal or starts a run."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone,time as day_time
import json,re
from . import db,runtime
from .matching import ROLE_ALIASES,LOCATION_ALIASES,canonical_role,role_matches,plausible_title,evaluate_job,company_key
from .models import Filters
from .result_views import company_page


def text_query(filters):
    # Treat user words as quoted literals, never FTS operators or SQL. Use a broad
    # candidate set and apply the same precise role evidence rules as agent search.
    terms=[]
    for role in filters.roles:
        target=canonical_role(role)
        if target in {'ai engineer','genai engineer'}:
            terms.extend(['artificial','intelligence','ai','genai','llm','llms','rag','langgraph','langchain','agentic','retrieval','generative','machine','learning','pytorch','tensorflow','transformer','foundation','vision','predictive','mlops','natural'])
        else:
            for alias in ROLE_ALIASES.get(target,[target]):terms.extend(re.findall(r'[^\W_]+',alias,flags=re.UNICODE))
    # OR cannot exclude an otherwise valid evidence match; final checks enforce
    # title aliases, related-role setting and all required skills exactly.
    return ' OR '.join('"'+word.replace('"','""')+'"' for word in dict.fromkeys(terms))


def candidate_sql(filters,now):
    where=['j.is_active=1','j.has_detail=1','(j.valid_through_ts IS NULL OR j.valid_through_ts>=?)'];args=[now.timestamp()]
    if filters.date_mode=='days':start=now-timedelta(days=filters.lookback_days);end=now
    else:
        zone=timezone(timedelta(minutes=-filters.timezone_offset))
        start=datetime.combine(filters.date_from,day_time.min,zone)
        end=datetime.combine(filters.date_to+timedelta(days=1),day_time.min,zone)
    date='j.published_ts>=? AND j.published_ts'+('<=?' if filters.date_mode=='days' else '<?')
    if filters.include_unknown_date:date='(j.published_ts IS NULL OR ('+date+'))'
    where.append('('+date+')');args.extend([start.timestamp(),end.timestamp()])
    exp="(j.exp_min BETWEEN ? AND ? AND COALESCE(j.exp_kind,'unknown')!='preferred')"
    if filters.include_unknown_experience:exp='('+exp+" OR j.exp_min IS NULL OR j.exp_kind='preferred')"
    where.append(exp);args.extend([filters.experience_min,filters.experience_max])
    if filters.workplace!='any':where.append('j.workplace=?');args.append(filters.workplace)
    if filters.source_scope=='selected':
        where.append('j.source IN ('+','.join('?' for _ in filters.sources)+')');args.extend(filters.sources)
    if filters.locations:
        clauses=[]
        for place in filters.locations:
            if place.lower()=='india':clauses.append("j.country_code IN ('IN','IND','in','ind')")
            for variant in LOCATION_ALIASES.get(place.lower(),[place]):
                clauses.append("lower(j.location) LIKE ? ESCAPE '\\'")
                args.append('%'+variant.lower().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
        where.append('('+' OR '.join(clauses)+')')
    if filters.companies:
        company_clauses=[]
        for company in filters.companies:
            ck=company_key(company)
            if ck:
                company_clauses.append("j.company_key LIKE ? ESCAPE '\\'")
                args.append('%'+ck.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
        if company_clauses:where.append('('+' OR '.join(company_clauses)+')')
    query=text_query(filters)
    if query:where.append('j.rowid IN (SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH ?)');args.append(query)
    # No arbitrary pre-filter LIMIT: totals count the filtered catalog, not a sample.
    return ' AND '.join(where),tuple(args)


def _metadata_passes(row,filters,profile=None):
    company=row.get('company') or ''
    if filters.companies and not any(company_key(c) in company_key(company) for c in filters.companies):return False
    if any(company_key(c) in company_key(company) for c in filters.excluded_companies):return False
    if filters.locations:
        variants=[value.lower() for place in filters.locations for value in LOCATION_ALIASES.get(place.lower(),[place])]
        loc=row.get('location') or ''
        cc=(row.get('country_code') or '').upper()
        if not (cc in ('IN','IND') and any(x.lower()=='india' for x in filters.locations)) and not any(re.search(r'(?<!\w)'+re.escape(place)+r'(?!\w)',loc,re.I) for place in variants):
            return False
    title=row.get('title') or ''
    if filters.roles:
        ai_requested=any(canonical_role(r) in ('ai engineer','genai engineer') for r in filters.roles)
        if ai_requested:
            if re.search(r'product manager|marketing manager|sales manager|account manager|recruit|business development',title,re.I):return False
            if not filters.include_related and any(canonical_role(r)=='genai engineer' for r in filters.roles) and re.search(r'\bqa\b|quality assurance|information security|cyber.?security|security engineer',title,re.I):return False
            if not plausible_title({'title':title,'description':''},filters.roles):return False
        elif not role_matches({'title':title,'description':''},filters.roles):
            return False
    if filters.compatible_only and profile and profile.get('experience_years') is not None:
        exp_min=row.get('exp_min');exp_kind=row.get('exp_kind') or 'unknown'
        if exp_min is not None and exp_kind!='preferred' and profile['experience_years']<exp_min:return False
        if profile['experience_years']<4 and (exp_min is None or exp_kind=='preferred') and re.search(r'\bdirector\b|\bvice president\b|\bchief\b|\bhead of\b|\bexpert\b|\barchitect\b|\blead\b|\bsenior\b|\bprincipal\b|\bstaff\b',title,re.I):return False
    return True


def candidate_rows(filters,now,*,extra_where='',extra_args=(),profile=None):
    where,args=candidate_sql(filters,now)
    if extra_where:where+=' AND '+extra_where;args+=tuple(extra_args)
    meta=db.query('SELECT j.id,j.title,j.company,j.country_code,j.location,j.exp_min,j.exp_kind,j.last_seen,j.is_active FROM job_cards j WHERE '+where,args)
    ids=[row['id'] for row in meta if _metadata_passes(row,filters,profile)]
    if not ids:return []
    chunks=[ids[i:i+500] for i in range(0,len(ids),500)]
    fetch_sql="""SELECT CASE WHEN length(COALESCE(json_extract(j.data,'$.description'),''))>30000
                THEN json_set(j.data,'$.description',substr(json_extract(j.data,'$.description'),1,30000))
                ELSE j.data END AS data,j.last_seen,j.is_active
               FROM jobs j WHERE j.id IN (SELECT value FROM json_each(?))"""
    if len(chunks)>1 and runtime.database_backend()=='turso':
        with ThreadPoolExecutor(max_workers=min(4,len(chunks))) as pool:
            rows=[row for part in pool.map(lambda c:db.query(fetch_sql,(json.dumps(c),)),chunks) for row in part]
        return rows
    rows=[]
    for chunk in chunks:
        rows.extend(db.query(fetch_sql,(json.dumps(chunk),)))
    return rows


def structured_page(filters,page,sort,group,statuses,now):
    """SQL pagination for broad anonymous browsing; no catalog-wide JSON transfer."""
    where,args=candidate_sql(filters,now)
    hidden=[identity for identity,status in statuses.items() if status=='hidden']
    if hidden:where+=' AND j.id NOT IN (SELECT value FROM json_each(?))';args+= (json.dumps(hidden),)
    cte="WITH eligible AS (SELECT j.id,j.company_key,j.published_ts,j.exp_min,row_number() OVER(PARTITION BY CASE WHEN j.apply_url<>'' THEN j.apply_url ELSE j.id END ORDER BY j.published_ts DESC,j.id) duplicate FROM job_cards j WHERE "+where+") "
    totals=db.query(cte+'SELECT count(*) total,count(DISTINCT company_key) companies FROM eligible WHERE duplicate=1',args)[0]
    counts={'exact':totals['total'],'related':0}
    if group=='related':return {'jobs':[],'total':0,'companies':0,'total_pages':0,'page':page,'total_all':totals['total'],'match_counts':counts}
    order='company_key' if sort=='company' else 'max(published_ts) DESC,company_key' if sort=='newest' else 'max(CASE WHEN exp_min IS NULL THEN 35 ELSE 45 END) DESC,max(published_ts) DESC,company_key'
    companies=db.query(cte+'SELECT company_key FROM eligible WHERE duplicate=1 GROUP BY company_key ORDER BY '+order+' LIMIT 18 OFFSET ?',(*args,(page-1)*18))
    keys=[row['company_key'] for row in companies];jobs=[]
    if keys:
        # Trim card descriptions and cap per-company deck payload; full list remains indexed.
        rows=db.query(cte+",picked AS (SELECT e.id,e.company_key,row_number() OVER(PARTITION BY e.company_key ORDER BY e.published_ts DESC,e.id) deck_pos FROM eligible e WHERE e.duplicate=1 AND e.company_key IN ("+','.join('?' for _ in keys)+")) SELECT json_set(j.data,'$.description',substr(json_extract(j.data,'$.description'),1,1200),'$.description_truncated',length(json_extract(j.data,'$.description'))>1200) data,j.last_seen,p.company_key AS ckey FROM picked p JOIN jobs j ON j.id=p.id WHERE p.deck_pos<=25 ORDER BY j.published_ts DESC,j.id",(*args,*keys))
        by_company={key:[] for key in keys}
        for row in rows:
            job=json.loads(row['data'])
            if job.get('needs_details') or not job.get('description'):continue
            job.update(status=statuses.get(job['id'],'new'),last_seen=row['last_seen'],is_active=True,match_group='exact')
            by_company.setdefault(row['ckey'],[]).append(job)
        jobs=[job for key in keys for job in by_company[key]]
    return {**totals,'jobs':jobs,'page':page,'total_pages':(totals['companies']+17)//18,'total_all':totals['total'],'match_counts':counts}


def search(filters,page=1,sort='fit',group='all',profile=None,statuses=None):
    profile=profile or {};statuses=statuses or {};result=[];seen=set();counts={'exact':0,'related':0}
    now=datetime.now(timezone.utc)
    if not (filters.roles or filters.locations or filters.required_skills or filters.preferred_skills or filters.companies or filters.excluded_companies or profile):
        data=structured_page(filters,page,sort,group,statuses,now)
        return {**data,'cached':True,'indexed':True,'result_schema':3,'scope_counts':{'current':data['total'],'earlier':0},'filters':filters.model_dump(mode='json')}
    for row in candidate_rows(filters,now,profile=profile):
        job=json.loads(row['data'])
        if job.get('needs_details') or not job.get('description'):continue
        job['is_active']=bool(row['is_active'])
        match,_=evaluate_job(job,filters,profile)
        if not match:continue
        score,why=match
        if job['apply_url'] in seen or statuses.get(job['id'])=='hidden':continue
        seen.add(job['apply_url']);kind=why['match_group'];counts[kind]+=1
        job.update(status=statuses.get(job['id'],'new'),last_seen=row['last_seen'],match_group=kind)
        if profile:job.update(score=score,reasons=why)
        result.append((job,score))
    total_all=len(result)
    if group!='all':result=[pair for pair in result if pair[0]['match_group']==group]
    if sort=='company':result.sort(key=lambda p:(company_key(p[0]['company']),-(p[1])))
    elif sort=='newest':result.sort(key=lambda p:p[0].get('published_at') or '',reverse=True)
    else:result.sort(key=lambda p:(p[1],p[0].get('published_at') or ''),reverse=True)
    data=company_page([pair[0] for pair in result],page)
    for job in data['jobs']:
        # Card payloads stay small; the full public posting loads on demand.
        body=job['description'];job['description']=body[:1200];job['description_truncated']=len(body)>1200
    return {**data,'cached':True,'indexed':True,'total_all':total_all,'match_counts':counts,
            'result_schema':3,'scope_counts':{'current':len(result),'earlier':0},'filters':filters.model_dump(mode='json')}
