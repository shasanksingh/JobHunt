from contextlib import asynccontextmanager
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit
from dotenv import load_dotenv
from fastapi import FastAPI,Request,HTTPException,UploadFile,File,Form,Depends
from fastapi.responses import JSONResponse,FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from . import db,ai,parsing,sources,service,runtime,search_queue
from .models import Credentials,AgentCreate,AgentConfirm,FilterConfirm,Filters,Message,JobStatus,Profile,AccountUpdate,EmployerSubmission,SubmissionReview,Registration,RecoverySetup,PasswordRecovery,AdminPasswordReset

ROOT=Path(__file__).resolve().parents[1]
if os.environ.get('PYTHON_DOTENV_DISABLED')!='1':load_dotenv(ROOT/'.env')
ORIGIN=(os.environ.get('APP_ORIGIN') or ('https://'+os.environ['VERCEL_URL'] if os.environ.get('VERCEL_URL') else 'http://127.0.0.1:4280')).rstrip('/')
ORIGINS={ORIGIN}
if ORIGIN=='http://127.0.0.1:4280':ORIGINS.add('http://localhost:4280')
COOKIE='jobhunt_session'


@asynccontextmanager
async def lifespan(app):
    runtime.validate()
    if runtime.database_backend()=='turso':db.check_schema()
    else:db.init()
    yield
    tasks=list(service.TASKS.values())
    for task in tasks:task.cancel()
    if tasks:await asyncio.gather(*tasks,return_exceptions=True)


APP_VERSION='20261216.1'

app=FastAPI(title='JobHunt',docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=list({urlsplit(ORIGIN).hostname,'127.0.0.1','localhost'}))


@app.middleware('http')
async def boundary(request,call_next):
    if request.method not in ['GET','HEAD','OPTIONS']:
        if request.headers.get('origin') not in ORIGINS or request.headers.get('sec-fetch-site')=='cross-site':return JSONResponse({'detail':'This action must come from your JobHunt application.'},403)
        try:
            declared=int(request.headers.get('content-length','0'))
        except ValueError:return JSONResponse({'detail':'Invalid content length.'},400)
        limit=3*1024*1024+65536 if request.url.path=='/api/agent/resume' else 80000
        if declared>limit:return JSONResponse({'detail':'Request is too large.'},413)
        # Enforce actual size too, even when content-length is absent.
        body=bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body)>limit:return JSONResponse({'detail':'Request is too large.'},413)
        request._body=bytes(body)
    response=await call_next(request)
    response.headers.update({'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'"})
    response.headers['X-JobHunt-Version']=APP_VERSION
    response.headers['Cache-Control']='no-store' if request.url.path.startswith('/api/') else 'no-cache'
    return response


def rate(request,key,limit=20,seconds=900):
    if not db.throttle(key+':'+(request.client.host if request.client else 'unknown'),limit,seconds):raise HTTPException(429,'Too many attempts. Please try again later.')


def user(request:Request):
    token=request.cookies.get(COOKIE,'')
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):raise HTTPException(401,'Sign in to continue.')
    found=db.query("SELECT u.id,u.email,u.name,EXISTS(SELECT 1 FROM account_recovery a WHERE a.user_id=u.id) AS recovery_configured,EXISTS(SELECT 1 FROM user_roles r WHERE r.user_id=u.id AND r.role='admin') AS is_admin FROM sessions s JOIN users u ON u.id=s.user_id WHERE token_hash=? AND expires>?",(db.digest(token),time.time()))
    if not found:raise HTTPException(401,'Your session expired. Please sign in again.')
    return found[0]


def own_agent(person):
    item=db.agent(person['id'])
    if not item:raise HTTPException(404,'Create your agent first.')
    return item


def no_running(item):
    if db.query("SELECT id FROM runs WHERE agent_id=? AND status='running'",(item['id'],)):raise HTTPException(409,'Wait for the current search or cancel it before editing the agent.')


def update(item,**fields):
    if not db.update_agent(item['id'],item['revision'],**fields):raise HTTPException(409,'This agent changed in another tab. Reload before saving.')


def with_session(person):
    token=secrets.token_urlsafe(32)
    db.execute('INSERT INTO sessions VALUES(?,?,?)',(db.digest(token),person['id'],time.time()+7*86400))
    response=JSONResponse({'user':person})
    response.set_cookie(COOKIE,token,max_age=7*86400,httponly=True,secure=os.environ.get('COOKIE_SECURE','false').lower()=='true',samesite='lax',path='/')
    return response


def email(value):
    result=value.strip().lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',result):raise HTTPException(400,'Enter a valid email address.')
    return result


@app.get('/api/health')
def health():
    try:db.check_schema()
    except (RuntimeError,sqlite3.Error):return JSONResponse({'status':'unavailable'},503)
    return {'status':'ok','version':APP_VERSION}


@app.get('/api/internal/maintenance')
async def maintenance(request:Request):
    secret=os.environ.get('CRON_SECRET','')
    if len(secret)<32 or not secrets.compare_digest(request.headers.get('authorization',''),'Bearer '+secret):
        raise HTTPException(401,'Unauthorized.')
    count=await search_queue.recover_pending()
    db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
    db.execute('DELETE FROM limits WHERE reset<?',(time.time(),))
    from . import inventory
    queued=await inventory.enqueue_daily() if runtime.queued() else 0
    return {'recovered':count,'inventory_queued':queued}


@app.post('/api/admin/queue/recover')
async def recover_queue(person=Depends(user)):
    if not person.get('is_admin'):raise HTTPException(403,'Administrator access is required.')
    return {'recovered':await search_queue.recover_pending()}


@app.get('/api/session')
def session(request:Request):
    try:person=user(request)
    except HTTPException:person=None
    return {'app_version':APP_VERSION,'user':person,'agent':db.public_agent(db.agent(person['id'])) if person else None,'ai_available':ai.available(),'sources':[]}


@app.get('/api/recovery/questions')
def recovery_questions():
    from .auth import QUESTIONS
    return {'questions':[{'id':key,'label':label} for key,label in QUESTIONS]}


@app.post('/api/register')
def register(data:Registration,request:Request):
    from .auth import normalize_answer
    rate(request,'register',6,3600);address=email(data.email);person={'id':db.uid(),'name':data.name,'email':address}
    hashed=db.password_hash(data.password)
    answer_hash=db.password_hash(normalize_answer(data.recovery_answer))
    try:
        with db.connection() as conn:
            conn.execute('INSERT INTO users VALUES(?,?,?,?,?)',(person['id'],address,data.name,hashed,time.time()))
            conn.execute('INSERT INTO account_recovery VALUES(?,?,?,?)',(person['id'],data.recovery_question,answer_hash,time.time()))
    except sqlite3.IntegrityError:raise HTTPException(409,'An account already exists for this email.') from None
    return with_session(person)


@app.put('/api/account/recovery')
def setup_recovery(data:RecoverySetup,request:Request,person=Depends(user)):
    from .auth import normalize_answer
    rate(request,'recovery-setup:'+person['id'],8,3600)
    old=db.query('SELECT password FROM users WHERE id=?',(person['id'],))[0]['password']
    if not db.password_check(data.current_password,old):raise HTTPException(400,'Current password is incorrect.')
    hashed=db.password_hash(normalize_answer(data.recovery_answer))
    with db.connection() as conn:
        if not conn.execute('SELECT id FROM users WHERE id=? AND password=?',(person['id'],old)).fetchone():
            raise HTTPException(409,'Account changed. Sign in and try again.')
        conn.execute('INSERT INTO account_recovery VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET question=excluded.question,answer_hash=excluded.answer_hash,updated=excluded.updated',(person['id'],data.recovery_question,hashed,time.time()))
    return {'ok':True}


@app.post('/api/password/forgot')
def forgot_password(data:PasswordRecovery,request:Request):
    from .auth import normalize_answer,DUMMY_HASH,set_password
    rate(request,'password-recovery',12,3600);address=email(data.email)
    if not db.throttle('password-recovery-email:'+address,5,3600):raise HTTPException(429,'Too many recovery attempts. Please try again later.')
    rows=db.query('SELECT u.id,u.password,a.question,a.answer_hash FROM users u JOIN account_recovery a ON a.user_id=u.id WHERE u.email=?',(address,))
    row=rows[0] if rows else None
    valid=db.password_check(normalize_answer(data.recovery_answer),row['answer_hash'] if row else DUMMY_HASH)
    if not row or not valid or row['question']!=data.recovery_question:
        raise HTTPException(400,'Recovery details could not be verified. Check your email, question and answer, or contact an administrator.')
    hashed=db.password_hash(data.password)
    with db.connection() as conn:
        current=conn.execute('SELECT u.password,a.answer_hash FROM users u JOIN account_recovery a ON a.user_id=u.id WHERE u.id=?',(row['id'],)).fetchone()
        if not current or current['password']!=row['password'] or current['answer_hash']!=row['answer_hash']:
            raise HTTPException(409,'Recovery details changed. Start again.')
        set_password(conn,row['id'],hashed,'recovery')
    return {'ok':True}


@app.post('/api/admin/password/reset')
def admin_reset_password(data:AdminPasswordReset,request:Request,person=Depends(user)):
    from .auth import set_password
    if not person.get('is_admin'):raise HTTPException(403,'Administrator access is required.')
    rate(request,'admin-password-reset:'+person['id'],8,3600)
    old=db.query('SELECT password FROM users WHERE id=?',(person['id'],))[0]['password']
    if not db.password_check(data.current_password,old):raise HTTPException(400,'Your current administrator password is incorrect.')
    address=email(data.email);hashed=db.password_hash(data.password)
    with db.connection() as conn:
        if not conn.execute("SELECT u.id FROM users u JOIN user_roles r ON r.user_id=u.id WHERE u.id=? AND u.password=? AND r.role='admin'",(person['id'],old)).fetchone():
            raise HTTPException(403,'Administrator access changed. Sign in again.')
        target=conn.execute('SELECT id FROM users WHERE email=?',(address,)).fetchone()
        if not target:raise HTTPException(404,'Account not found.')
        set_password(conn,target['id'],hashed,'admin',person['id'])
    return {'ok':True,'signed_out':target['id']==person['id']}


@app.post('/api/login')
def login(data:Credentials,request:Request):
    rate(request,'login',25,900);address=email(data.email)
    if not db.throttle('login-email:'+address,10,900):raise HTTPException(429,'Too many attempts for this account. Please try later.')
    found=db.query('SELECT * FROM users WHERE email=?',(address,))
    stored=found[0]['password'] if found else '00000000000000000000000000000000:0000000000000000000000000000000000000000000000000000000000000000'
    valid=db.password_check(data.password,stored)
    if not found or not valid:raise HTTPException(401,'Email or password is incorrect.')
    return with_session({key:found[0][key] for key in ['id','name','email']})


@app.patch('/api/account')
def update_account(data:AccountUpdate,person=Depends(user)):
    db.execute('UPDATE users SET name=? WHERE id=?',(data.name,person['id']))
    return {'user':{**person,'name':data.name}}


@app.post('/api/logout')
def logout(request:Request):
    db.execute('DELETE FROM sessions WHERE token_hash=?',(db.digest(request.cookies.get(COOKIE,'')),))
    response=JSONResponse({'ok':True});response.delete_cookie(COOKIE,path='/');return response


@app.post('/api/employer-requests')
def submit_employer(data:EmployerSubmission,request:Request,person=Depends(user)):
    from . import submissions
    rate(request,'employer-request:'+person['id'],10,3600)
    return submissions.suggest(person,data)


@app.get('/api/employer-requests')
def my_employer_requests(person=Depends(user)):
    from . import submissions
    return submissions.listing(person)


@app.get('/api/admin/employer-requests')
def admin_employer_requests(person=Depends(user)):
    from . import submissions
    return submissions.listing(person,admin=True)


@app.get('/api/admin/employer-request-count')
def admin_request_count(person=Depends(user)):
    if not person.get('is_admin'):raise HTTPException(403,'Administrator access is required.')
    return {'pending':db.query("SELECT COUNT(*) AS n FROM employer_submissions WHERE status='pending'")[0]['n']}


@app.post('/api/admin/employer-requests/{identity}/review')
async def review_employer_request(identity:str,data:SubmissionReview,person=Depends(user)):
    from . import submissions
    return await submissions.review(person,identity,data)


@app.get('/api/admin/employers')
def employer_health(person=Depends(user)):
    if not person.get('is_admin'):raise HTTPException(403,'Administrator access is required.')
    counts=db.query('SELECT status,COUNT(*) AS total FROM employer_directory GROUP BY status')
    completeness=db.query('SELECT crawl_completeness,COUNT(*) AS total FROM source_health GROUP BY crawl_completeness')
    failures=db.query('SELECT failure_category,COUNT(*) AS total FROM source_health WHERE failure_category IS NOT NULL GROUP BY failure_category')
    health=db.query('SELECT * FROM source_health ORDER BY source_key')
    for row in health:row['notices']=json.loads(row['notices']) if isinstance(row['notices'],str) else row['notices']
    return {'counts':counts,'completeness':completeness,'failure_categories':failures,'source_health':health,'employers':db.query('SELECT * FROM employer_directory ORDER BY name')}


@app.get('/api/agent')
def get_agent(person=Depends(user)):return {'agent':db.public_agent(db.agent(person['id']))}


@app.post('/api/agent')
def create_agent(data:AgentCreate,person=Depends(user)):
    try:db.execute('INSERT INTO agents(id,user_id,name,created,messages) VALUES(?,?,?,?,?)',(db.uid(),person['id'],data.name,time.time(),db.encode([{'role':'assistant','text':'Let’s start with your resume. Upload a PDF, DOCX or TXT file, or paste its text. You will review the extracted profile before we discuss your search.'}])))
    except sqlite3.IntegrityError:raise HTTPException(409,'You already have an agent. Delete it before creating a new one.') from None
    return {'agent':db.public_agent(db.agent(person['id']))}


@app.delete('/api/agent')
def delete_agent(person=Depends(user)):
    item=own_agent(person);service.cancel(item['id']);db.execute('DELETE FROM agents WHERE id=? AND user_id=?',(item['id'],person['id']))
    return {'ok':True}


@app.post('/api/agent/resume')
async def upload_resume(request:Request,file:UploadFile|None=File(default=None),text:str=Form(default=''),use_ai:bool=Form(default=False),person=Depends(user)):
    rate(request,'resume:'+person['id'],10,3600);item=own_agent(person);no_running(item)
    if item['stage'] not in ['resume','review']:raise HTTPException(409,'This agent already has a confirmed resume. Delete it to start with a different resume.')
    try:
        filename='Pasted resume.txt'
        if file:
            filename=(file.filename or 'resume.txt').replace('\\','/').rsplit('/',1)[-1][:140]
            data=await file.read(3*1024*1024+1)
        else:data=text.encode('utf-8')
        content=await asyncio.to_thread(parsing.extract_resume,filename,data)
        profile=parsing.basic_profile(content);method='Local text extraction and keyword matching; review every field.'
        if use_ai:
            profile=(await ai.resume_profile(content)).model_dump();method='AI-assisted extraction; review every field.'
        profile=Profile.model_validate(profile).model_dump()
    except Exception as error:
        if isinstance(error,(ValueError,UnicodeError)):raise HTTPException(400,str(error)[:300]) from None
        raise HTTPException(400,'The document could not be read. Try a text-based PDF, DOCX, TXT or paste the text.') from None
    messages=[{'role':'assistant','text':'Resume received. I found the skills shown below. How many years of total professional experience do you have? Reply with a number such as 2.1 years, or confirm the profile below. Then tell me the roles and locations you want.'}]
    update(item,resume_text=content,resume_name=filename,profile=profile,messages=messages,stage='review')
    return {'agent':db.public_agent(db.agent(person['id'])),'method':method}


@app.post('/api/agent/profile')
def confirm_profile(data:AgentConfirm,person=Depends(user)):
    item=own_agent(person);no_running(item)
    if not item['resume_text'] or item['stage'] not in ['review','requirements','ready']:raise HTTPException(409,'Upload your resume first.')
    if any(len(skill)>80 or not skill for skill in data.profile.skills):raise HTTPException(400,'Each skill must contain 1 to 80 characters.')
    if data.profile.experience_years is None:raise HTTPException(400,'Confirm your total professional experience before continuing, for example 2.2 years.')
    filters=item['filters'] or Filters(preferred_skills=data.profile.skills[:8]).model_dump(mode='json')
    if data.profile.experience_years is not None and (item['profile'].get('experience_years')!=data.profile.experience_years or (filters.get('experience_min',0),filters.get('experience_max',6))==(0,6)):
        filters={**filters,**parsing.experience_window(data.profile.experience_years)}
    filters=parsing.profile_filters(data.profile.model_dump(),filters,item['resume_text'],infer_location=True)
    messages=item['messages']+[{'role':'assistant','text':'Profile confirmed. What role are you looking for, where can you work, and how recently should jobs have been posted? You can describe your requirements here, then review the exact date and experience filters.'}]
    update(item,profile=data.profile.model_dump(),filters=filters,messages=messages[-30:],stage='requirements')
    return {'agent':db.public_agent(db.agent(person['id']))}


async def begin_search(item,request,person):
    no_running(item);rate(request,'search:'+person['id'],8,3600)
    run_id=db.uid()
    try:
        with db.connection() as c:
            c.execute('INSERT INTO runs(id,agent_id,status,started,summary) VALUES(?,?,?,?,?)',(run_id,item['id'],'running',time.time(),db.encode({'stage':'queued','boards_total':0,'boards_done':0,'activity':[]})))
            if runtime.queued():
                snapshot={k:item[k] for k in ['filters','profile']}
                c.execute('INSERT INTO queue_outbox VALUES(?,?,NULL,?)',(run_id,time.time(),db.encode(snapshot)))
    except sqlite3.IntegrityError:raise HTTPException(409,'A search is already running.') from None
    try:
        await asyncio.to_thread(service.seed_index,item,run_id)
    except service.SearchStopped:
        return run_id
    except (sqlite3.Error,ValueError,KeyError,TypeError):
        pass  # Fresh scans can continue if the local index is unavailable or contains an old row.
    if runtime.queued():
        try:await search_queue.publish(run_id)
        except Exception:
            # A timeout may mean the queue accepted the message. Let a claimed worker continue.
            claimed=db.query('SELECT run_id FROM search_leases WHERE run_id=? AND expires>?',(run_id,time.time()))
            if not claimed:
                db.execute("UPDATE runs SET status='failed',finished=?,summary=? WHERE id=? AND status='running'",(time.time(),db.encode({'stage':'failed','errors':[{'source':'queue','message':'Search could not be queued. Please refresh to retry.'}]}),run_id))
                raise HTTPException(503,'Search could not be queued. Please refresh to retry.') from None
    else:service.launch(item,run_id)
    return run_id


def filter_summary(filters):
    place=', '.join(filters.locations) or 'all locations'
    date=f'last {filters.lookback_days} '+('day' if filters.lookback_days==1 else 'days') if filters.date_mode=='days' else f'{filters.date_from} to {filters.date_to}'
    coverage=(', '.join(filters.companies) if filters.companies else 'all connected and discoverable employers' if filters.source_scope=='all' and filters.discover_companies else 'all connected employers' if filters.source_scope=='all' else f'{len(filters.sources)} selected employer boards'+(' plus public discovery' if filters.discover_companies else ''))
    return f"Here is the search: {', '.join(filters.roles) or 'all roles'}; {place}; {filters.experience_min:g}-{filters.experience_max:g} years stated minimum experience; {date}; {filters.workplace} workplace. Companies: {coverage}. Unknown dates are {'included and labelled' if filters.include_unknown_date else 'excluded'}. Are these filters okay? Confirm to apply them and search, or tell me what to change."


@app.post('/api/agent/chat')
async def chat(data:Message,request:Request,person=Depends(user)):
    rate(request,'chat:'+person['id'],30,3600);item=own_agent(person);no_running(item)
    if item['stage']=='resume':raise HTTPException(409,'Please attach or paste your resume first.')
    messages=item['messages']+[{'role':'user','text':data.message}]
    yes=bool(re.fullmatch(r'(?:yes(?:[,! ]+(?:please|search|go ahead))?|ok(?:ay)?|confirm(?:ed)?|looks good|search(?: now| again)?|go ahead)[.! ]*',data.message,re.I))
    if item['stage']=='review':
        profile=Profile.model_validate(item['profile'])
        years=re.search(r'(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*(?:years?|yrs?)?\s*(?:of (?:total )?(?:professional )?experience)?[.! ]*$',data.message,re.I)
        if years and float(years[1])<=60:profile.experience_years=float(years[1]);profile.experience_evidence='Confirmed by you in chat.'
        elif not yes:raise HTTPException(400,'Tell me your total experience as a number, for example 2.1 years, or use Confirm profile below.')
        if profile.experience_years is None:raise HTTPException(400,'Tell me your total professional experience, for example 2.2 years, before I propose matching jobs.')
        filters=item['filters'] or Filters(preferred_skills=profile.skills[:8]).model_dump(mode='json')
        if profile.experience_years is not None:
            filters={**filters,**parsing.experience_window(profile.experience_years)}
        filters=parsing.profile_filters(profile.model_dump(),filters,item['resume_text'],infer_location=True)
        messages.append({'role':'assistant','text':'Profile confirmed. What role, locations, experience range and posting window would you like? For example: GenAI Engineer in India, 1-3 years, posted in the last 7 days.'})
        update(item,profile=profile.model_dump(),filters=filters,messages=messages[-30:],stage='requirements')
        return {'agent':db.public_agent(db.agent(person['id']))}
    proposed=any(m.get('kind')=='proposal' for m in item['messages'][-2:])
    if yes and item['stage']=='ready' and not proposed and item['messages'] and item['messages'][-1].get('kind')=='search_started':
        return {'agent':db.public_agent(item),'notice':'Your confirmed search is already available. Use Refresh to check new openings.'}
    if yes and (proposed or item['stage']=='ready'):
        filters=Filters.model_validate(item['filters'])
        if filters.compatible_only and item['profile'].get('experience_years') is None:raise HTTPException(400,'Confirm your years of experience before enabling compatibility.')
        messages.append({'role':'assistant','text':'Filters confirmed. I am checking employer boards, verifying dates and experience, and ranking matching jobs. Follow the live search activity below.','kind':'search_started'})
        update(item,stage='ready',messages=messages[-30:])
        item=db.agent(person['id']);run_id=await begin_search(item,request,person)
        return {'agent':db.public_agent(item),'run_id':run_id}
    if yes:raise HTTPException(400,'Describe the jobs you want first, then I will ask you to confirm the filters.')
    try:
        current=item['filters']
        if re.search(r'gen[ -]?ai|generative ai|llm|matching.*profile|my resume',data.message,re.I):
            current=parsing.profile_filters(item['profile'],current,item['resume_text'],infer_location=True)
        filters=await ai.requirements(data.message,item['profile'],current) if data.use_ai else Filters.model_validate(parsing.basic_requirements(data.message,item['profile'],current))
        for key in filters.sources:sources.validate_source(key)
    except ValueError:raise HTTPException(400,'Please review the role, posting window and experience range, then try again.') from None
    messages.append({'role':'assistant','text':filter_summary(filters),'kind':'proposal'})
    update(item,filters=filters.model_dump(mode='json'),messages=messages[-30:],stage='requirements')
    return {'agent':db.public_agent(db.agent(person['id']))}


@app.post('/api/agent/filters')
def confirm_filters(data:FilterConfirm,person=Depends(user)):
    item=own_agent(person);no_running(item)
    if item['stage'] not in ['requirements','ready']:raise HTTPException(409,'Confirm your resume profile first.')
    try:
        for key in data.filters.sources:sources.validate_source(key)
    except ValueError as error:raise HTTPException(400,str(error)) from None
    if data.filters.compatible_only and item['profile'].get('experience_years') is None:raise HTTPException(400,'Confirm your total experience before enabling candidate compatibility.')
    update(item,filters=data.filters.model_dump(mode='json'),stage='ready')
    return {'agent':db.public_agent(db.agent(person['id']))}


@app.post('/api/search')
async def run_search(request:Request,person=Depends(user)):
    item=own_agent(person)
    if item['stage']!='ready':raise HTTPException(409,'Confirm your resume and filters before searching.')
    return {'run_id':await begin_search(item,request,person)}


@app.post('/api/search/cancel')
def cancel_search(person=Depends(user)):
    item=own_agent(person);service.cancel(item['id']);return {'ok':True}


@app.get('/api/jobs')
def jobs(status:str='all',sort:str='fit',page:int=1,group:str='all',scope:str='current',company:str='',person=Depends(user)):
    from .matching import evaluate_job,company_key
    from .result_views import company_page
    from collections import Counter
    item=own_agent(person)
    if status not in ['all','saved','applied','interview','hidden']:raise HTTPException(400,'Unknown job status.')
    if scope not in ['current','earlier']:raise HTTPException(400,'Unknown discovery view.')
    if group not in ['all','exact','related']:raise HTTPException(400,'Unknown match group.')
    if sort not in ['fit','newest']:raise HTTPException(400,'Unknown sort.')
    if page<1 or page>500 or len(company)>120:raise HTTPException(400,'Invalid page or company.')
    runs=db.query("SELECT id,status,summary FROM runs WHERE agent_id=? AND status!='library' ORDER BY started DESC LIMIT 1",(item['id'],))
    latest=runs[0] if runs else None
    if latest:latest['summary']=db.strip_execution_metrics(json.loads(latest['summary']))
    rows=db.query('SELECT j.data,j.first_seen,j.last_seen,j.is_active,m.run_id,m.score,m.reasons,m.status FROM matches m JOIN jobs j ON j.id=m.job_id WHERE m.agent_id=?',(item['id'],))
    from .alignment import candidate_profile
    profile=candidate_profile(item['profile'],item.get('resume_text',''))
    filters=Filters.model_validate(item['filters'] or {});current=[];earlier=[];tracked=[];matched_ids=set()
    for row in rows:
        job=json.loads(row.pop('data'));job['is_active']=bool(row['is_active']);matched_ids.add(job['id']);original=json.loads(row['reasons']);row['reasons']=original
        evaluated,why=evaluate_job(job,filters,profile)
        if evaluated:
            row['score'],row['reasons']=evaluated
            job['discovery_state']='current' if latest and row['run_id']==latest['id'] and row['last_seen']>time.time()-600 else 'retained'
        else:
            job['discovery_state']='earlier';job['current_filter_note']=why[0]
        result={**job,**row}
        if row['status']!='hidden':(current if evaluated else earlier).append(result)
        if row['status']==status:tracked.append(result)
    if status=='all' and latest:
        # Include newly indexed eligible vacancies, even if this agent's last scan
        # never reached their employer. Reads do not mutate saved/applied states.
        urls={row['apply_url'] for row in current}
        for indexed in service.recent_index(filters,service.selected_sources(filters)):
            job=json.loads(indexed['data'])
            if job['id'] in matched_ids or job.get('needs_details') or not job.get('description') or job['apply_url'] in urls:continue
            evaluated,_=evaluate_job(job,filters,profile)
            if not evaluated:continue
            score,reasons=evaluated;urls.add(job['apply_url'])
            current.append({**job,'run_id':latest['id'],'score':score,'reasons':reasons,'status':'new','discovery_state':'current','last_seen':indexed['last_seen'],'first_seen':indexed['last_seen']})
    result=(earlier if scope=='earlier' else current) if status=='all' else tracked
    if company:result=[j for j in result if company_key(j['company'])==company_key(company)]
    counts={'exact':sum(j['reasons'].get('match_group','exact')=='exact' for j in result),'related':sum(j['reasons'].get('match_group')=='related' for j in result)}
    total_all=len(result)
    if group!='all':result=[j for j in result if j['reasons'].get('match_group','exact')==group]
    result.sort(key=lambda j:(j['reasons'].get('match_group','exact')=='exact',j['score'],j.get('published_at') or '') if sort=='fit' else (j.get('published_at') or '',j['score']),reverse=True)
    companies=Counter(j['company'] for j in earlier)
    return {**company_page(result,page),'result_schema':3,'app_version':APP_VERSION,'total_all':total_all,'match_counts':counts,'scope_counts':{'current':len(current),'earlier':len(earlier)},'earlier_companies':[{'name':name,'count':count} for name,count in sorted(companies.items())],'earlier_reasons':dict(Counter(j['current_filter_note'] for j in earlier)),'saved_count':sum(r['status']=='saved' for r in rows),'scope':scope,'latest_run':latest}


@app.patch('/api/jobs/{job_id}')
def job_status(job_id:str,data:JobStatus,person=Depends(user)):
    if not db.agent(person['id']):
        try:db.execute('INSERT INTO agents(id,user_id,name,created) VALUES(?,?,?,?)',(db.uid(),person['id'],'My job search',time.time()))
        except sqlite3.IntegrityError:pass
    item=own_agent(person)
    if not db.execute('UPDATE matches SET status=? WHERE agent_id=? AND job_id=?',(data.status,item['id'],job_id)):
        rows=db.query('SELECT data FROM jobs WHERE id=?',(job_id,))
        if not rows:raise HTTPException(404,'Job is not in the employer listing cache.')
        # Public vacancies can be saved independently of running a personalised search.
        job=json.loads(rows[0]['data'])
        from .matching import rank_job
        filters=Filters.model_validate(item['filters'] or {})
        score,reasons=rank_job(job,filters,item['profile'],['Saved from the employer cache. Current search filters were not applied to this listing.'])
        library='library_'+item['id']
        with db.connection() as conn:
            conn.execute("INSERT OR IGNORE INTO runs(id,agent_id,status,started,finished) VALUES(?,?,'library',?,?)",(library,item['id'],time.time(),time.time()))
            conn.execute('INSERT INTO matches(agent_id,job_id,run_id,score,reasons,status) VALUES(?,?,?,?,?,?) ON CONFLICT(agent_id,job_id) DO UPDATE SET status=excluded.status',(item['id'],job_id,library,score,db.encode(reasons),data.status))
    return {'ok':True}


@app.get('/api/catalog')
def catalog(request:Request,page:int=1,filters:str|None=None,sort:str='fit',group:str='all'):
    if page<1 or page>500 or sort not in {'fit','newest','company'} or group not in {'all','exact','related'}:raise HTTPException(400,'Invalid catalog page, sort or group.')
    try:
        if filters is not None and len(filters)>16000:raise ValueError()
        selected=Filters.model_validate_json(filters) if filters is not None else Filters(roles=[],experience_max=60,lookback_days=365)
    except ValueError:raise HTTPException(400,'Choose valid search filters and ranges.') from None
    try:person=user(request);item=db.agent(person['id'])
    except HTTPException:item=None
    profile={}
    if selected.compatible_only or selected.resume_match:
        if not item:raise HTTPException(401,'Sign in and confirm your resume to use personalised compatibility filters.')
        if item['profile'].get('experience_years') is None:raise HTTPException(400,'Confirm your resume profile before using compatibility filters.')
        from .alignment import candidate_profile
        profile=candidate_profile(item['profile'],item.get('resume_text',''))
    statuses={r['job_id']:r['status'] for r in db.query('SELECT job_id,status FROM matches WHERE agent_id=?',(item['id'],))} if item else {}
    from .catalog import search
    return {**search(selected,page,sort,group,profile,statuses),'app_version':APP_VERSION}


@app.get('/api/catalog/{job_id}')
def catalog_detail(job_id:str):
    rows=db.query('SELECT data,is_active FROM jobs WHERE id=?',(job_id,))
    if not rows:raise HTTPException(404,'Employer posting not found.')
    job=json.loads(rows[0]['data'])
    if job.get('needs_details') or not job.get('description'):raise HTTPException(404,'Public posting details are not verified.')
    return {'job':{**job,'is_active':bool(rows[0]['is_active'])}}


@app.post('/api/classic/search')
async def classic_search(data:FilterConfirm,request:Request,person=Depends(user)):
    try:
        for key in data.filters.sources:sources.validate_source(key)
    except ValueError as error:raise HTTPException(400,str(error)) from None
    item=db.agent(person['id'])
    if not item:
        try:db.execute('INSERT INTO agents(id,user_id,name,created,messages) VALUES(?,?,?,?,?)',(db.uid(),person['id'],'My job search',time.time(),db.encode([{'role':'assistant','text':'Welcome. Attach a resume to start a personalised agent search, or use Classic Search directly.'}])))
        except sqlite3.IntegrityError:pass
        item=own_agent(person)
    no_running(item)
    if data.filters.compatible_only and item['profile'].get('experience_years') is None:raise HTTPException(400,'Candidate compatibility needs a confirmed resume profile. Turn it off for a classic search.')
    update(item,filters=data.filters.model_dump(mode='json'))
    item=db.agent(person['id'])
    return {'agent':db.public_agent(item),'run_id':await begin_search(item,request,person)}


@app.post('/api/source/resolve')
def resolve_source(data:Message,person=Depends(user)):
    from .enterprise import source_from_url
    try:
        key=source_from_url(data.message) if data.message.startswith('https://') else data.message
        sources.validate_source(key or '')
    except (ValueError,TypeError):raise HTTPException(400,'Paste a supported employer career-board URL, such as Zoho, SmartRecruiters, Ashby, Greenhouse or Workday.') from None
    return {'source':{'id':key,'name':sources.NAMES.get(key,key.split(':')[1])}}


app.mount('/assets',StaticFiles(directory=ROOT/'static'),name='assets')


@app.get('/{path:path}')
def index(path:str):
    if path.startswith('api/') or '.' in path:raise HTTPException(404,'Not found.')
    return FileResponse(ROOT/'static/index.html')
