import asyncio,json,os,sqlite3,time
from pathlib import Path
root=Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0,str(root))
path=root/'.local/search-validation.sqlite'
if not path.exists():
 with sqlite3.connect(root/'.local/jobhunt.sqlite') as a,sqlite3.connect(path) as b:a.backup(b)
os.environ['JOBHUNT_DB']=str(path)
from app import db,service
async def main():
 db.init();person=db.query('SELECT user_id FROM agents LIMIT 1')[0];agent=db.agent(person['user_id'])
 for label in ['refresh','repeat']:
  run=db.uid();db.execute("INSERT INTO runs(id,agent_id,status,started) VALUES(?,?,'running',?)",(run,agent['id'],time.time()))
  start=time.perf_counter();await service.search(agent,run)
  record=db.query('SELECT status,summary FROM runs WHERE id=?',(run,))[0];s=json.loads(record['summary'])
  rows=db.query('SELECT j.data,m.score,m.reasons FROM matches m JOIN jobs j ON j.id=m.job_id WHERE run_id=? ORDER BY m.score DESC',(run,))
  print(json.dumps({'pass':label,'status':record['status'],'matches':len(rows),'checked':s['fetched'],'cached_feeds':s['cached_boards'],'match_groups':dict(__import__('collections').Counter(json.loads(r['reasons']).get('match_group','exact') for r in rows)),'source_notices':len(s['errors'])},ensure_ascii=False),flush=True)
  results=[]
  for row in rows:
   j=json.loads(row['data']);r=json.loads(row['reasons']);results.append({k:j.get(k) for k in ['company','title','location','published_at','experience','apply_url','source']});results[-1]['role_evidence']=r.get('role_evidence');results[-1]['match_group']=r.get('match_group');results[-1]['review_flags']=r.get('review_flags')
  (root/f'.local/{label}-search-report.json').write_text(json.dumps({'summary':s,'jobs':results},ensure_ascii=False,indent=2),encoding='utf-8')
asyncio.run(main())
