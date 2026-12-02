from pathlib import Path
import os,sys,time,json
from datetime import datetime,timedelta,timezone
root=Path('D:/Project/JobHunt');sys.path.insert(0,str(root));os.chdir(root)
os.environ['JOBHUNT_DB']=str(root/'.local/decks-qa.sqlite')
from app import db,sources,service
from app.models import Filters
db.init()
if not db.query("SELECT id FROM users WHERE id='deck-user'"):
 db.execute('INSERT INTO users VALUES(?,?,?,?,?)',('deck-user','deck@example.test','Deck Preview',db.password_hash('Deck Preview QA 123!'),time.time()))
 db.execute("INSERT INTO user_roles VALUES('deck-user','admin')")
 filters=Filters(roles=['GenAI Engineer'],locations=['India'],lookback_days=1,experience_min=0,experience_max=2.1,compatible_only=True).model_dump(mode='json')
 db.execute('INSERT INTO agents(id,user_id,name,stage,profile,filters,created) VALUES(?,?,?,?,?,?,?)',('deck-agent','deck-user','My next chapter','ready',db.encode({'name':'Deck Preview','skills':['Python','RAG','LLM'],'experience_years':2.1}),db.encode(filters),time.time()))
 for run,offset in [('deck-old',-100),('deck-new',0)]:db.execute("INSERT INTO runs(id,agent_id,status,started,summary) VALUES(?,'deck-agent','complete',?,?)",(run,time.time()+offset,db.encode({'matched':7,'boards_total':129,'boards_done':129})))
 for n,company in enumerate(['Oracle','Oracle','Oracle','Barclays','HCLTech','American Express','Amazon','Conde Nast','Rubrik']):
  posted=(datetime.now(timezone.utc)-timedelta(hours=2 if n<7 else 49)).isoformat()
  job=sources.normalize('ashby:openai',{'id':'deck-job-'+str(n),'title':['AI Engineer','Python Engineer, GenAI','RAG Engineer'][n%3],'location':'Bengaluru, India','descriptionPlain':'Develop RAG applications with Python, LLMs, LangGraph and FastAPI.\nMinimum 1-3 years of professional experience.\nDesign retrieval evaluation and deploy reliable services.','publishedAt':posted,'jobUrl':'https://example.com/jobs/'+str(n),'isListed':True})
  job['company']=company;service.store_jobs([job],time.time())
  db.execute('INSERT INTO matches VALUES(?,?,?,?,?,?)',('deck-agent',job['id'],'deck-old' if n<5 else 'deck-new',86,db.encode({'match_group':'exact','reasons':[],'matched_skills':['Python','RAG'],'evidence':[]}),'new'))
print('Isolated UI fixtures ready')
