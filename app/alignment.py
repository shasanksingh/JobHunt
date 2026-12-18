"""Evidence-based resume alignment; employer marketing and generic AI are not signals."""
import re
from .parsing import skills_in,has_term,TERM_LOOKUP

CORE={
 'retrieval':r'\brag\b|retrieval.augmented|vector (?:database|db|store|search)|semantic search|hybrid search',
 'LLM applications':r'\bllms?\b|large language models?|azure openai|openai (?:api|models?)|amazon bedrock|prompt engineering|structured (?:outputs|extraction)',
 'agents and chatbots':r'agentic|ai agents?|multi.agent|chatbots?|conversational ai|\bmcp\b|langgraph|langchain|llamaindex|tool.call|function.call',
 'model training':r'machine[- ]learning|deep[- ]learning|pytorch|tensorflow|pretrain|fine.tun|transformer',
}
GENAI={'retrieval','LLM applications','agents and chatbots'}
ACTION=r'\b(?:build(?:ing|s)?|built|develop(?:ed|ing|s)?|design(?:ed|ing|s)?|implement(?:s|ed|ing)?|integrat(?:e[sd]?|ing)|deploy(?:s|ed|ing)?|evaluat(?:e[sd]?|ing)|optimi[sz](?:e[sd]?|ing)|orchestrat(?:e[sd]?|ing)|fine.tun(?:e[sd]?|ing)|pretrain(?:s|ed|ing)?|train(?:s|ing|ed)?|maintain(?:s|ed|ing)?)\b'
DEVELOPMENT_ACTION=ACTION.replace('|maintain(?:s|ed|ing)?','')
ROLE_HEADERS=r'position (?:overview|summary)|role (?:overview|summary)|what you will be doing|what you.ll be doing|(?:key |main |essential |primary )?(?:responsibilities|duties|functions)|roles? (?:&|and) responsibilities|(?:minimum |basic |required )?qualifications|job requirements|skills (?:and|&) experience|your day.to.day|what you will bring|what you.ll bring|what you(?:.ll| will) (?:do|build)|your (?:role|impact|responsibilities)|the opportunity|about (?:the|this) role|job description|qualifications|requirements|what (?:you bring|we.re looking for)'
COMPANY_HEADERS=r'about (?:us|the company|our company)|company overview|who we are|about [a-z][a-z .&-]{1,45}|equal (?:employment|opportunity)|benefits|what we offer'
CODING_ASSISTANTS=r'github copilot|cursor|joule|ai coding|ai.assisted coding|coding assistants?'
FUNCTION_MISMATCH=r'security engineer|information security|quality assurance|\bqa engineer|embedded|core infrastructure|platform software engineer|data analytics|stress testing|product manager|marketing manager|sales manager|account manager|recruit|business development'

def candidate_profile(profile,resume_text=''):
    result=dict(profile)
    text=' '.join(profile.get('skills',[]))+' '+profile.get('headline','')+' '+resume_text
    categories={name for name,pattern in CORE.items() if re.search(pattern,text,re.I)}
    if has_term(text,'RAG'):categories.add('LLM applications')
    tools=skills_in(text)+[TERM_LOOKUP.get(s.casefold(),s) for s in profile.get('skills',[])]
    result['_alignment_categories']=sorted(categories)
    result['_alignment_tools']=list(dict.fromkeys(tools))
    return result

def relevant_sentences(body):
    section='role';sentences=[]
    for line in body.splitlines():
        line=line.strip(' \t#:-*\u2022')
        if not line:continue
        heading=line.rstrip(':')
        if len(heading)<90 and re.fullmatch(ROLE_HEADERS,heading,re.I):section='role';continue
        if len(heading)<90 and re.fullmatch(r'preferred (?:qualifications|requirements|skills)|nice.to.have|desired qualifications',heading,re.I):section='optional';continue
        if len(heading)<90 and re.fullmatch(COMPANY_HEADERS,heading,re.I):section='company';continue
        if section!='role':continue
        for sentence in re.split(r'(?<=[.!?;])\s+',line):
            if re.match(r'(?:about (?:us|our company|the company)|company overview)\b',sentence,re.I):continue
            if re.search(r'we are (?:a |the )?(?:leader|leading|global)|our (?:mission|company|customers|products)\b|trusted by|as a (?:global|world) leader|company overview|equal opportunity',sentence,re.I):continue
            if re.search(r'awareness of|nice.to.have|familiarity with|preferred (?:experience|skill)',sentence,re.I):continue
            sentences.append(sentence)
    return sentences

def assess(job,filters,profile,*,related=False):
    targets=' '.join(filters.roles).lower()
    if not filters.resume_match and not re.search(r'gen[ -]?ai|generative|\bai\b|llm',targets):return None,None
    profile=profile if '_alignment_categories' in profile else candidate_profile(profile)
    if not re.search(r'gen[ -]?ai|generative|\bai\b|llm',targets) and not set(profile['_alignment_categories'])&GENAI:return None,None
    categories=set(profile['_alignment_categories']);has_resume=bool(profile.get('skills') or profile.get('_alignment_tools'))
    genai_resume=bool(categories&GENAI)
    if genai_resume and re.search(FUNCTION_MISMATCH,job['title'],re.I):
        return None,'Primary role is outside your documented GenAI application-development background.'
    # A GenAI paragraph does not replace an explicitly named primary stack.
    specializations={'ARM':r'\barm\b','CUDA':r'\bcuda\b','FPGA':r'\bfpga\b','ABAP':r'\babap\b','COBOL':r'\bcobol\b','Go':r'\b(?:go|golang)\b','TypeScript':r'\btypescript\b','Node.js':r'\bnode\.?js\b','C++':r'(?<!\w)c\+\+(?!\w)','C#':r'(?<!\w)c#(?!\w)'}
    named=[name for name,pattern in specializations.items() if re.search(pattern,job['title'],re.I)]
    if has_resume and named and not any(any(has_term(tool,name) or name=='Go' and tool.lower()=='golang' for tool in profile['_alignment_tools']) for name in named):
        return None,'The primary stack named in the job title is not documented in your resume: '+', '.join(named)+'.'
    sentences=relevant_sentences(job.get('description',''))
    duties=[];job_categories=set()
    for sentence in sentences:
        if not re.search(ACTION,sentence,re.I):continue
        found={name for name,pattern in CORE.items() if re.search(pattern,sentence,re.I)}
        if not found:continue
        if re.search(CODING_ASSISTANTS,sentence,re.I) and not re.search(r'\brag\b|chatbot|agentic|vector|azure openai|integrat.{0,50}(?:llm|openai)|deploy.{0,50}(?:llm|model)',sentence,re.I):continue
        duties.append({'quote':sentence[:500],'categories':sorted(found)});job_categories.update(found)
    focus=(categories & {'model training'}) if related else GENAI if genai_resume or not has_resume else categories
    focused=[d for d in duties if set(d['categories'])&focus]
    if not focused:return None,'No concrete role responsibilities match your documented AI/GenAI work; incidental AI mentions are excluded.'
    if genai_resume and not any(re.search(DEVELOPMENT_ACTION,d['quote'],re.I) for d in focused):
        return None,'AI work is limited to operations or maintenance; no aligned development responsibilities were found.'
    if genai_resume and re.search(r'\b(?:data|applied|research) scientist|research engineer',job['title'],re.I) and not job_categories&{'retrieval','agents and chatbots'}:
        if 'model training' not in categories:return None,'Primary work is model training or research rather than your documented LLM application projects.'
    evidence_text=' '.join(sentences)
    cloud_tools={'AWS','Azure','GCP','Docker','Kubernetes'}
    ignored={'Generative AI','AI','Gen AI','GenAI','Git','CI/CD','Linux','Bash'}|cloud_tools
    matches=[tool for tool in profile['_alignment_tools'] if tool not in ignored and has_term(evidence_text,tool)]
    cloud_matches=[tool for tool in profile['_alignment_tools'] if tool in cloud_tools and has_term(evidence_text,tool)]
    shared=(categories&job_categories)&focus
    # A matched task category counts once even when several aliases repeat it.
    supporting=[sentence for sentence in sentences if re.search(ACTION,sentence,re.I) and re.search(r'python|fastapi|\bapis?\b|backend|document.process|\bocr\b|model evaluation',sentence,re.I)]
    strong_specific=((related or not genai_resume) and 'model training' in categories and bool(focused)) or any(re.search(r'\brag\b|retrieval.augmented|chatbot|\bmcp\b|langgraph|vector (?:database|search|store)',d['quote'],re.I) for d in focused)
    leveraged=False
    if has_resume:
        if not shared:return None,'Role responsibilities do not overlap your documented resume capabilities.'
        if shared&GENAI:
            # Allow genuine GenAI/AI engineering roles with adjacent tools/frameworks while ranking exact-tool matches higher.
            effective_matches=matches or cloud_matches
            implicit_core=len(shared) if not any(tool in matches for tool in ['RAG','LLM','LangGraph','LangChain','LlamaIndex','MCP']) else 0
            strong_tools=bool(matches) and (len(matches)+implicit_core>=2 or len(shared)>=2) and (len(set(d['quote'] for d in focused)|set(supporting))>=2 or strong_specific or len(shared)>=2)
            leveraged=not strong_tools
            matches=effective_matches or matches
        else:
            if not matches:return None,'No substantive technical overlap with your resume in the role requirements.'
            implicit_core=len(shared) if not any(tool in matches for tool in ['RAG','LLM','LangGraph','LangChain','LlamaIndex','MCP']) else 0
            if len(matches)+implicit_core<2 and len(shared)<2:return None,'Only one technical overlap was found; this role is not among your most aligned matches.'
            if len(set(d['quote'] for d in focused)|set(supporting))<2 and not strong_specific and len(shared)<2:return None,'Insufficient hands-on task evidence for a strong resume match.'
    if leveraged:
        score=min(74,60+4*len(shared)+min(8,2*len(matches))+min(4,2*len(focused)))
        label='Aligned role (skill leverage)'
    else:
        score=min(98,72+5*len(shared)+min(12,2*len(matches))+min(6,2*len(focused)))
        label='Strong resume match' if has_resume else 'Relevant AI engineering duties'
    return {'label':label,'score':score,'matched_capabilities':sorted(shared or job_categories&focus),'matched_technologies':matches,'job_evidence':focused[:4],'policy':'Concrete role duties and capability leverage; generic AI, company marketing and coding-assistant usage are excluded.'},None
