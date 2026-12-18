from io import BytesIO
import re
import zipfile
from xml.etree import ElementTree
from pypdf import PdfReader

SKILLS=['Python','Java','JavaScript','TypeScript','SQL','FastAPI','Flask','Django','Spring Boot','RAG','LangGraph','LangChain','LlamaIndex','LangSmith','MCP','PyTorch','TensorFlow','scikit-learn','Pandas','NumPy','AWS','Azure','GCP','Docker','Kubernetes','Linux','Bash','PostgreSQL','MySQL','SQLite','Redis','MongoDB','Kafka','SQS','S3','EC2','EKS','Lambda','Bedrock','SageMaker','LoRA','QLoRA','vLLM','NLP','Transformers','BERT','React','Next.js','Git','CI/CD','Terraform','Elasticsearch','OpenSearch','FAISS','Qdrant','Pinecone','Machine Learning','Deep Learning','LLM','Generative AI']
ALIASES={'Vector DB':['vector db','vector database','vector store','faiss','qdrant','pinecone','vectro db'],'Embeddings':['embedding','embeddings'],'Generative AI':['genai','gen ai','generative ai'],'Machine Learning':['machine learning','machine-learning','ml'],'Deep Learning':['deep learning','deep-learning'],'Spring Boot':['springboot','spring boot'],'scikit-learn':['sklearn','scikit-learn'],'Kubernetes':['k8s','kubernetes'],'PostgreSQL':['postgres','postgresql'],'LLM':['llm','llms','large language model','large language models'],'AWS':['aws','amazon web services'],'JavaScript':['javascript'],'Next.js':['next.js','nextjs'],'NLP':['nlp','natural language processing']}


TERM_LOOKUP={word.casefold():key for key,values in ALIASES.items() for word in [key]+values}


def has_term(text,term):
    lowered=text.casefold()
    canonical=TERM_LOOKUP.get(term.casefold(),term)
    aliases=ALIASES.get(canonical,[term])
    return any(alias.casefold() in lowered and re.search(r'(?<![\w])'+re.escape(alias)+r'(?![\w])',text,re.I) for alias in aliases)


def skills_in(text):
    lowered=text.casefold()
    return [skill for skill in SKILLS if any(alias.casefold() in lowered for alias in ALIASES.get(skill,[skill])) and has_term(text,skill)]


def extract_resume(filename,data):
    if not data or len(data)>3*1024*1024:raise ValueError('Upload a non-empty resume up to 3 MB.')
    suffix=filename.lower().rsplit('.',1)[-1]
    if suffix=='pdf':
        if not data.startswith(b'%PDF-'):raise ValueError('The file is not a valid PDF.')
        reader=PdfReader(BytesIO(data))
        if reader.is_encrypted:raise ValueError('Use an unencrypted resume PDF.')
        if len(reader.pages)>20:raise ValueError('Resume PDFs must contain at most 20 pages.')
        text='\n'.join(page.extract_text() or '' for page in reader.pages)
    elif suffix=='docx':
        with zipfile.ZipFile(BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist())>10*1024*1024:raise ValueError('The expanded document is too large.')
            xml=archive.read('word/document.xml')
        root=ElementTree.fromstring(xml)
        text='\n'.join(''.join(p.itertext()) for p in root.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p'))
    elif suffix=='txt':text=data.decode('utf-8-sig')
    else:raise ValueError('Choose a PDF, DOCX or UTF-8 TXT resume.')
    text=re.sub(r'[ \t]+',' ',text).strip()
    if len(text)<60:raise ValueError('Too little readable text. Upload a text-based resume or paste its text. Scanned PDFs need OCR first.')
    if len(text)>60000:raise ValueError('The resume exceeds 60,000 text characters. Use a shorter document.')
    return text


def basic_profile(text):
    lines=[line.strip() for line in text.splitlines() if line.strip()]
    return {'name':lines[0][:100] if lines else '', 'headline':'', 'skills':skills_in(text),'experience_years':None,'experience_evidence':'Please confirm total experience; overlapping roles are not automatically added.','summary':''}


def experience(text):
    candidates=[]
    for match in re.finditer(r'(?P<lo>\d{1,2}(?:\.\d+)?)\s*(?:(?:-|\u2013|\u2014|to)\s*(?P<hi>\d{1,2}(?:\.\d+)?)(?P<upper_plus>\+)?|(?P<plus>\+))?\s*(?:years?|yrs?)\b',text,re.I):
        start=max(0,text.rfind('\n',0,match.start())+1);end=text.find('\n',match.end());end=end if end>=0 else min(len(text),match.end()+150)
        quote=text[start:end].strip()[:500]
        near=text[max(start,match.start()-60):min(end,match.end()+120)]
        suffix_context=text[match.end():min(end,match.end()+140)]
        domain_tenure=bool(re.match(r'\s+(?:in|of)\s+(?:data |software |platform |cloud[- ]native |cloud |devops|engineering|develop|architect|python|java|machine learning|ai\b|ml\b|leading|building|designing|managing)',suffix_context,re.I))
        standalone=quote.strip(' \t-\u2022*')==match.group(0).strip()
        if not re.search(r'experience|background|working|professional',near,re.I) and not domain_tenure and not standalone:continue
        if re.search(r'our (?:company|business)|company (?:has|with)|business for|serving (?:customers|clients)|loyalty subscription|over \d[\d,]* (?:customers|members)|founded|established|in business|years? (?:of history|of heritage|of excellence|in operation)',quote,re.I) and not re.search(r'you (?:have|bring)|candidate|qualifications|requirements|years? of (?:professional|relevant|work|industry|hands.on) experience',near,re.I):continue
        lo=float(match['lo']);hi=float(match['hi']) if match['hi'] and not match['upper_plus'] else None
        if lo>60 or hi is not None and (hi<lo or hi>60):continue
        prefix=text[max(start,match.start()-45):match.start()]
        suffix=text[match.end():min(end,match.end()+70)]
        # A preferred framework must not make a mandatory years requirement optional.
        suffix=re.sub(r'\([^)]*\)','',suffix)
        headings=list(re.finditer(r'(?mi)^\s*(preferred|desired|bonus|nice.to.have|basic|required|minimum|essential)\s+(?:qualifications|requirements|skills)\s*:?\s*$',text[:match.start()]))
        optional_section=bool(headings and re.match(r'preferred|desired|bonus|nice',headings[-1][1],re.I))
        preferred=optional_section or bool(re.search(r'ideally|preferably|preferred|nice.to.have|bonus',prefix,re.I) or re.match(r'\s*(?:(?:of )?(?:professional |work |relevant )?experience\s*)?(?:is |are )?preferred\b',suffix,re.I))
        required=bool(re.search(r'requir|minimum|at least|must',prefix,re.I))
        kind='preferred' if preferred else 'required' if required else 'stated'
        priority=(kind!='preferred',bool(re.search(r'overall|total|professional|industry',near,re.I)))
        candidates.append((priority,lo,hi,kind,quote))
    if not candidates:return {'min':None,'max':None,'kind':'unspecified','evidence':''}
    _,lo,hi,kind,quote=max(candidates,key=lambda item:(item[0][0],item[1],item[0][1]))
    return {'min':lo,'max':hi,'kind':kind,'evidence':quote}



def job_experience(job):
    """Combine body requirements with explicit years in an employer's job title."""
    body=experience(job.get('description',''))
    title=job.get('title','')
    candidates=[body] if body['min'] is not None else []
    pattern=r'\d{1,2}(?:\.\d+)?\s*(?:(?:-|\u2013|\u2014|to)\s*\d{1,2}(?:\.\d+)?\+?|\+)?\s*(?:years?|yrs?|yoe)\b'
    for match in re.finditer(pattern,title,re.I):
        parsed=experience(re.sub(r'yoe\b','years',match.group(0),flags=re.I))
        if parsed['min'] is not None:
            candidates.append({**parsed,'kind':'required','evidence':title[:500]})
    if not candidates:return body
    mandatory=[item for item in candidates if item['kind']!='preferred']
    return max(mandatory or candidates,key=lambda item:item['min'])


def experience_window(years):
    """A suggested range around confirmed experience; exact compatibility is still checked."""
    import math
    anchor=math.floor(float(years))
    return {'experience_min':max(0,anchor-1),'experience_max':min(60,anchor+1),'compatible_only':True}


def profile_filters(profile,current,resume_text='',infer_location=False):
    """Draft safe agent defaults from confirmed professional evidence, never broaden a user's search."""
    out=dict(current)
    text=' '.join(profile.get('skills',[]))+' '+profile.get('headline','')+' '+resume_text
    if not out.get('roles'):
        if re.search(r'gen[ -]?ai|generative ai|\bllms?\b|\brag\b|langgraph|langchain|chatbot',text,re.I):out['roles']=['GenAI Engineer']
        elif re.search(r'machine learning|pytorch|tensorflow',text,re.I):out['roles']=['Machine Learning Engineer']
        elif profile.get('headline'):out['roles']=[profile['headline']]
    if profile.get('experience_years') is not None:
        if (out.get('experience_min',0),out.get('experience_max',6))==(0,6):out.update(experience_window(profile['experience_years']))
        out['compatible_only']=True
    out['resume_match']=True
    if infer_location and not out.get('locations') and re.search(r'\bindia\b|gurugram|gurgaon|delhi ncr|bhubaneswar|bengaluru|hyderabad|noida|pune|chennai',resume_text,re.I):
        out['locations']=['India']
    return out


def basic_requirements(prompt,profile,defaults):
    out=dict(defaults);text=re.sub(r'\bgen\s+ai\b','genai',prompt.lower())
    roles=[]
    for pattern,title in [('genai engineer|generative ai engineer','GenAI Engineer'),('ai engineer|artificial intelligence engineer','AI Engineer'),('machine learning engineer|ml engineer','Machine Learning Engineer'),('data scientist','Data Scientist'),('python developer|python engineer','Python Developer'),('backend engineer|backend developer','Backend Engineer'),('software engineer|software developer','Software Engineer'),('data engineer','Data Engineer'),('devops engineer','DevOps Engineer'),('mlops engineer','MLOps Engineer'),('frontend engineer|frontend developer|front-end engineer','Frontend Engineer'),('full.stack engineer|full.stack developer','Full Stack Engineer'),('applied scientist','Applied Scientist'),('research scientist','Research Scientist'),('platform engineer','Platform Engineer')]:
        if re.search(r'\b(?:'+pattern+r')\b',text):roles.append(title)
    # Conversational job requests often omit the word 'engineer'.
    if re.search(r'\b(?:genai|generative ai|llm)(?:\s+(?:jobs?|roles?|positions?|openings?))?\b',text):roles=['GenAI Engineer']+roles
    elif re.search(r'\b(?:ai|artificial intelligence)\s+(?:jobs?|roles?|positions?|openings?)\b',text):roles=['AI Engineer']+roles
    elif re.search(r'\b(?:ml|machine learning)\s+(?:jobs?|roles?|positions?|openings?)\b',text):roles=['Machine Learning Engineer']+roles
    if roles:out['roles']=list(dict.fromkeys(roles))
    if re.search(r'match(?:ing|es)? (?:my|the|above|this|your)|according to (?:my|the)|based on (?:my|the)|my (?:resume|profile)|above profile',text):
        out=profile_filters(profile,out)

    if 'remote' in text:out['workplace']='remote'
    elif 'hybrid' in text:out['workplace']='hybrid'
    elif 'onsite' in text or 'on-site' in text:out['workplace']='onsite'
    days=re.search(r'(?:last|past)\s+(\d+)\s*(day|hour|week)',text)
    if days:out.update(date_mode='days',lookback_days=min(365,max(1,round(int(days[1])*(7 if days[2]=='week' else 1/24 if days[2]=='hour' else 1)))))
    if 'today' in text:out.update(date_mode='days',lookback_days=1)
    years=re.search(r'(\d+(?:\.\d+)?)\s*(?:-|\u2013|\u2014|to)\s*(\d+(?:\.\d+)?)\s*(?:years?|yrs?)',text)
    if years:out.update(experience_min=float(years[1]),experience_max=float(years[2]))
    elif profile.get('experience_years') is not None and (out.get('experience_min',0),out.get('experience_max',6))==(0,6):
        out.update(experience_window(profile['experience_years']))
    cities=['India','Bengaluru','Bangalore','Hyderabad','Pune','Mumbai','Delhi','Chennai','Noida','Gurugram','Gurgaon','United States','United Kingdom','London','Singapore','Germany','Canada']
    locations=[city for city in cities if re.search(r'\b'+re.escape(city.lower())+r'\b',text)]
    if locations:out['locations']=locations
    if re.search(r'all (?:locations|countries)|anywhere|worldwide',text):out['locations']=[]
    if re.search(r'all (?:roles|jobs)|any role',text):out['roles']=[];out['resume_match']=False
    if re.search(r'any workplace|any work mode',text):out['workplace']='any'
    names={'infosys':'Infosys','hcl':'HCLTech','hcltech':'HCLTech','tcs':'TCS','accenture':'Accenture','adobe':'Adobe','salesforce':'Salesforce','walmart':'Walmart','dell':'Dell','google':'Google','microsoft':'Microsoft','amazon':'Amazon'}
    companies=[name for word,name in names.items() if re.search(r'\b'+word+r'\b',text)]
    if companies:out['companies']=list(dict.fromkeys(companies))
    if re.search(r'all compan|any compan|all employer',text):out['companies']=[];out['source_scope']='all';out['discover_companies']=True
    if re.search(r'(?:include|show) (?:jobs with )?(?:unknown|unverified|missing) dates',text):out['include_unknown_date']=True
    if re.search(r'(?:exclude|hide) (?:jobs with )?(?:unknown|unverified|missing) dates',text):out['include_unknown_date']=False
    if re.search(r'any skills?|broader skills?|skill leverage|ignore (?:my )?skills?|don.?t (?:limit|filter|restrict) (?:by |to )?(?:my )?(?:exact )?skills?',text):out['resume_match']=False
    out['preferred_skills']=skills_in(prompt) or out.get('preferred_skills') or profile.get('skills',[])[:8]
    return out
