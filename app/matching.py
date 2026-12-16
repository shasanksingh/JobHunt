from datetime import datetime,timedelta,timezone,time
import re
from .parsing import has_term

ROLE_ALIASES={'ai engineer':['ai engineer','artificial intelligence engineer','generative ai','genai','llm engineer','applied ai'],'genai engineer':['generative ai','genai','llm engineer','ai engineer'],'machine learning engineer':['machine learning engineer','ml engineer','machine learning scientist'],'backend engineer':['backend engineer','backend developer','back-end engineer'],'python developer':['python developer','python engineer'],'data scientist':['data scientist','applied scientist']}
LOCATION_ALIASES={'bengaluru':['bengaluru','bangalore'],'bangalore':['bengaluru','bangalore'],'gurugram':['gurugram','gurgaon'],'gurgaon':['gurugram','gurgaon'],'india':['india','in -','trivandrum','thiruvananthapuram','surat','kochi','kolkata','calcutta','ahmedabad','jaipur','coimbatore','indore','nagpur','lucknow','kerala','gujarat','bengaluru','bangalore','hyderabad','mumbai','pune','chennai','gurugram','gurgaon','noida','new delhi']}


def parse_time(value):
    try:
        out=datetime.fromisoformat(value.replace('Z','+00:00'))
        return out if out.tzinfo else out.replace(tzinfo=timezone.utc)
    except (ValueError,AttributeError):return None


def canonical_role(value):
    value=re.sub(r'\bgen[\s_-]*ai\b','genai',value.lower())
    value=re.sub(r'\bartificial intelligence\b','ai',value)
    return re.sub(r'\s+',' ',value).strip()


def role_evidence(job,requested):
    if not requested:return {'type':'all roles','quote':''}
    title=canonical_role(job['title'])
    if any(canonical_role(r) in ['ai engineer','genai engineer'] for r in requested) and re.search(r'product manager|marketing manager|sales manager|account manager|recruit|business development',title):return None
    if re.search(r'\bqa\b|quality assurance|information security|cyber.?security|security engineer',title) and any(canonical_role(r)=='genai engineer' for r in requested):return None
    technical=bool(re.search(r'engineer|developer|scientist|architect|consultant|technical|mlops|data science|associate.*(?:ai|data)',title))
    if not technical and re.search(r'manager|analyst|specialist|associate',title):technical=bool(re.search(r'(?:build|develop|design|implement|deploy|pretrain|fine.tun).{0,120}(?:llm|large language|gen.?ai|retrieval|agentic|transformer|foundation model)',job.get('description',''),re.I|re.S))
    for role in requested:
        target=canonical_role(role)
        aliases=ROLE_ALIASES.get(target,[target])
        if target=='genai engineer':aliases=['genai','generative ai','llm engineer','agentic ai','conversational ai']
        if any(re.search(r'(?<!\w)'+re.escape(alias)+r'(?!\w)',title) for alias in aliases):return {'type':'title','quote':job['title']}
        if target in ['ai engineer','genai engineer'] and technical:
            body=job.get('description','')[:30000]
            signals=r'gen[ -]?ai|generative ai|large language models?|\bllms?\b|retrieval.augmented|\brag\b|langgraph|langchain|agentic|ai agents?|azure openai|amazon bedrock'
            if target=='ai engineer':signals+='|machine learning|deep learning|artificial intelligence'
            if re.search(r'product manager|sales manager|account manager|recruit|business development',title):continue
            for sentence in re.split(r'\n|(?<=[.!?;])\s+',body):
                if not re.search(signals,sentence,re.I):continue
                if re.search(r'awareness of|familiarity with|nice.to.have|company overview|about (?:us|the company)|we are a leader',sentence,re.I):continue
                if re.search(r'build|develop|design|implement|integrat|deploy|hands.on|proficien|experience (?:with|in|building|developing)|strong (?:knowledge|understanding)',sentence,re.I):return {'type':'responsibilities','quote':' '.join(sentence.split())[:400]}
    return None


def role_matches(job,requested):return role_evidence(job,requested) is not None


def plausible_title(job,roles):
    if not roles:return True
    if role_matches(job,roles):return True
    if any(canonical_role(r) in ['ai engineer','genai engineer'] for r in roles):return bool(re.search(r'engineer|developer|scientist|architect|consultant|technical|mlops|data|associate|analyst|specialist|manager',job['title'],re.I))
    return True


def company_key(value):
    word=re.sub(r'\W','',value.casefold())
    return {'tataconsultancyservices':'tcs','hcltechnologies':'hcltech','ernstandyoung':'ey'}.get(word,word)


def filter_job(job,filters,profile,now=None,skip_date=False):
    now=now or datetime.now(timezone.utc);title=job['title'].lower();reasons=[]
    if job.get('is_active') is False or job.get('is_active')==0:return False,['Employer vacancy was absent from two complete inventories.']
    closes=parse_time(job.get('valid_through'))
    if closes and closes<now:return False,['Employer application deadline has passed.']
    if filters.source_scope=='selected' and job.get('source') not in filters.sources:return False,['Employer source is outside your selected boards.']
    if filters.companies and not any(company_key(company) in company_key(job['company']) for company in filters.companies):return False,['Company does not match your selection.']
    if any(company_key(company) in company_key(job['company']) for company in filters.excluded_companies):return False,['Company excluded.']
    if filters.workplace!='any' and job['workplace']!=filters.workplace:return False,['Workplace does not match.']
    if filters.locations:
        variants=[value.lower() for place in filters.locations for value in LOCATION_ALIASES.get(place.lower(),[place])]
        if not (job.get('country_code')=='IN' and any(x.lower()=='india' for x in filters.locations)) and not any(re.search(r'(?<!\w)'+re.escape(place)+r'(?!\w)',job['location'],re.I) for place in variants):return False,['Location or remote eligibility not confirmed for the selected region.']
    if not role_matches(job,filters.roles):return False,['Role does not match the selected titles.']
    exp=job['experience']
    if exp['min'] is None:
        if not filters.include_unknown_experience:return False,['Experience not specified.']
        reasons.append('Experience unspecified: check the original requirements.')
    elif exp['kind']=='preferred':
        if not filters.include_unknown_experience:return False,['Only preferred experience is stated; required experience is unknown.']
        reasons.append(f"Preferred experience: {exp['min']:g}+ years; required experience unspecified.")
    else:
        if not filters.experience_min<=exp['min']<=filters.experience_max:return False,['Stated minimum experience is outside your filter.']
        reasons.append(f"Stated minimum experience: {exp['min']:g} years.")
        if filters.compatible_only and profile.get('experience_years') is not None:
            candidate=profile['experience_years']
            if candidate<exp['min']:return False,['Your confirmed experience is below the stated job minimum.']
            if exp['max'] is not None and candidate>exp['max']:
                if re.search(r'(?:maximum|at most|no more than|not (?:more than|exceed)|up to)\s*'+re.escape(f"{exp['max']:g}")+r'\s*(?:years?|yrs?)',exp.get('evidence',''),re.I):return False,['Your confirmed experience exceeds an explicit employer maximum.']
                reasons.append('Your experience exceeds the advertised target range; review level and compensation.')
    for skill in filters.required_skills:
        if not has_term(job['description'],skill):return False,[f'Required search skill missing: {skill}.']
    if skip_date:return True,reasons
    posted=parse_time(job.get('published_at'))
    if posted is None:
        if not filters.include_unknown_date:return False,['Publication date unverified.']
        reasons.append('Posting date unknown; first discovery is not publication.')
    else:
        if filters.date_mode=='days':start=now-timedelta(days=filters.lookback_days);end=now
        else:
            zone=timezone(timedelta(minutes=-filters.timezone_offset))
            start=datetime.combine(filters.date_from,time.min,zone)
            end=datetime.combine(filters.date_to+timedelta(days=1),time.min,zone)
        inside=start<=posted<=end if filters.date_mode=='days' else start<=posted<end
        if not inside:
            if job.get('date_precision')=='day' and posted<=end and posted+timedelta(days=1)>start:return False,['Employer supplies a date only; exact posting time is needed to confirm your window.']
            return False,['Publication date is outside your selected window.']
        reasons.append('Source publication date is inside your selected window.')
    return True,reasons


def rank_job(job,filters,profile,reasons):
    profile_skills=profile.get('skills',[])
    wanted=list(dict.fromkeys(filters.preferred_skills+filters.required_skills+profile_skills))
    matched=[skill for skill in wanted if has_term(job['description'],skill)]
    missing=[skill for skill in filters.required_skills+filters.preferred_skills if not has_term(job['description'],skill)]
    denominator=max(1,len(wanted));score=round(min(100,35+55*len(matched)/denominator+(10 if job['experience']['min'] is not None else 0)))
    evidence=[]
    for skill in matched[:8]:
        lines=[line.strip() for line in job['description'].splitlines() if has_term(line,skill)]
        evidence.append({'skill':skill,'quote':(lines[0] if lines else job['description'])[:350]})
    return score,{'role_evidence':role_evidence(job,filters.roles),'reasons':reasons,'matched_skills':matched,'missing_preferences':list(dict.fromkeys(missing)),'evidence':evidence,'score_label':'Transparent skill-fit rubric; not a hiring probability.'}


def related_role_evidence(job,roles):
    if re.search(r'product manager|marketing manager|sales manager|account manager|recruit|business development',job['title'],re.I):return None
    if not any(canonical_role(r) in ['genai engineer','ai engineer'] for r in roles):return None
    if not re.search(r'engineer|developer|scientist|architect|technical|data science|mlops',job['title'],re.I):
        if not re.search(r'manager|analyst|specialist|associate',job['title'],re.I) or not re.search(r'python|\bsql\b|(?:build|develop|design|pretrain|fine.tun).{0,120}(?:machine.learning|deep.learning|transformer|foundation model)',job.get('description',''),re.I|re.S):return None
    if re.search(r'\bqa\b|quality assurance|information security|cyber.?security|security engineer',job['title'],re.I):
        evidence=role_evidence({**job,'title':'Software Engineer'},roles)
        if evidence:return {**evidence,'type':'related AI quality/security'}
    body=job.get('description','')[:30000]
    for sentence in re.split(r'\n|(?<=[.!?;])\s+',body):
        if not re.search(r'machine[- ]learning|deep[- ]learning|transformer|foundation models?|computer vision|natural language processing|predictive models?|pytorch|tensorflow|mlops',sentence,re.I):continue
        if re.search(r'awareness|familiarity|nice.to.have|about us|company overview',sentence,re.I):continue
        if re.search(r'build|develop|design|deploy|implement|train|fine.tun|experience (?:with|in)|hands.on|proficien',sentence,re.I):return {'type':'related AI/ML','quote':' '.join(sentence.split())[:350]}
    return None


def evaluate_job(job,filters,profile,skip_date=False):
    from .parsing import job_experience
    job['experience']=job_experience(job)
    okay,why=filter_job(job,filters,profile,skip_date=skip_date)
    related=None
    if not okay and filters.include_related and why==['Role does not match the selected titles.']:
        related=related_role_evidence(job,filters.roles)
        if related:
            hard=filters.model_copy(deep=True);hard.roles=[]
            okay,why=filter_job(job,hard,profile,skip_date=skip_date)
    if not okay:return None,why
    # A requested AI role must overlap the actual resume, even when the employer
    # lists no numeric experience. Manual search without a resume still works.
    skills=[s for s in profile.get('skills',[]) if s.lower() not in ['ai','genai','generative ai','artificial intelligence']]
    if filters.compatible_only and skills and not any(has_term(job.get('description',''),s) for s in skills):
        return None,['No documented technical skill overlap with your resume.']
    senior_scope=bool(re.search(r'\bdirector\b|\bvice president\b|\bchief\b|\bhead of\b|\bexpert\b|\barchitect\b|\blead\b|\bsenior\b|\bprincipal\b|\bstaff\b',job['title'],re.I))
    if filters.compatible_only and profile.get('experience_years',100)<4 and senior_scope and (job['experience']['min'] is None or job['experience']['kind']=='preferred'):
        return None,['Senior leadership or specialist role has no compatible junior experience range; review separately.']
    from .alignment import assess
    alignment,alignment_error=assess(job,filters,profile,related=bool(related))
    if alignment_error:return None,[alignment_error]
    score,explanation=rank_job(job,filters,profile,why)
    if alignment:
        explanation['alignment']=alignment
        score=round(.8*alignment['score']+.2*score)
        explanation['score_label']='Resume alignment from documented duties and technical overlap; not a hiring probability.'
    explanation['match_group']='related' if related else 'exact'
    review=[]
    if job['experience']['min'] is None or job['experience']['kind']=='preferred':review.append('Required years are unspecified; compatibility with your experience is not confirmed.')
    if filters.compatible_only and profile.get('experience_years',100)<4 and re.search(r'\bsenior\b|\bstaff\b|\blead\b|\bprincipal\b',job['title'],re.I):review.append('Senior title: review scope and level against your experience.')
    explanation['review_flags']=review;explanation['reasons']+=review
    if related:explanation['role_evidence']=related;score=max(0,score-15)
    return (score,explanation),[]


def candidate_priority(job):
    title=canonical_role(job['title'])
    score=5 if re.search(r'genai|generative|llm|ai engineer|machine learning|applied scientist',title) else 4 if re.search(r'engineer|developer|scientist',title) else 1
    return (score,job.get('published_at') or job.get('listed_date') or '')
