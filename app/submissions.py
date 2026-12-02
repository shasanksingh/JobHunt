"""Private employer suggestions and administrator-reviewed public connections."""
import ipaddress,re,sqlite3,time
from urllib.parse import urlsplit
from fastapi import HTTPException
from . import db,enterprise,sources


def public_url(value):
 try:
  u=urlsplit(value.strip());host=(u.hostname or '').lower()
  if u.scheme!='https' or u.username or u.password or u.port not in (None,443):raise ValueError()
  if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{1,250})[a-z0-9]',host) or '.' not in host or host.endswith(('.local','.internal','.localhost','.test')):raise ValueError()
  try:ipaddress.ip_address(host)
  except ValueError:pass
  else:raise ValueError()
  if host=='localhost':raise ValueError()
 except ValueError:raise HTTPException(422,'Use a public HTTPS employer career or job-posting URL without credentials.') from None
 return sources.clean_url(value.strip())


def suggest(person,data):
 url=public_url(data.url);identity=db.uid();key=enterprise.source_from_url(url)
 try:db.execute('INSERT INTO employer_submissions(id,user_id,company,url,notes,source_key,created) VALUES(?,?,?,?,?,?,?)',(identity,person['id'],data.company,url,data.notes,key,time.time()))
 except sqlite3.IntegrityError:raise HTTPException(409,'You already submitted this link. Check its status in My requests.') from None
 return {'id':identity,'status':'pending'}


def listing(person,admin=False):
 if admin and not person.get('is_admin'):raise HTTPException(403,'Administrator access is required.')
 where='' if admin else ' WHERE user_id=?';args=() if admin else (person['id'],)
 rows=db.query('SELECT id,company,url,notes,status,admin_note,source_key,created,reviewed FROM employer_submissions'+where+' ORDER BY created DESC LIMIT 200',args)
 return {'requests':rows}


async def review(person,identity,data):
 if not person.get('is_admin'):raise HTTPException(403,'Administrator access is required.')
 rows=db.query('SELECT * FROM employer_submissions WHERE id=?',(identity,))
 if not rows:raise HTTPException(404,'Request not found.')
 row=rows[0]
 if row['status']!='pending':raise HTTPException(409,'This request has already been reviewed.')
 key=row['source_key']
 if data.action=='approve':
  if not key:raise HTTPException(422,'This link needs a supported career-feed integration before it can be approved. Leave it pending or explain the issue in a rejection note.')
  sources.validate_source(key)
  # Requests cannot trigger arbitrary network fetches. Only adapter-generated, validated hosts are used.
  import asyncio,httpx
  from .models import Filters
  try:
   async with httpx.AsyncClient(timeout=12,follow_redirects=False) as client:jobs=await asyncio.wait_for(sources.fetch_board(client,key,Filters(roles=[],locations=[])),timeout=30)
  except (httpx.HTTPError,ValueError,TimeoutError):raise HTTPException(422,'The public career feed could not be verified. The request remains pending.') from None
  # Register only after verification and atomically resolve competing reviews.
  with db.connection() as c:
   changed=c.execute("UPDATE employer_submissions SET status='approved',admin_note=?,reviewed=?,reviewed_by=? WHERE id=? AND status='pending'",(data.note,time.time(),person['id'],identity)).rowcount
   if not changed:raise HTTPException(409,'Another administrator already reviewed this request.')
   c.execute('INSERT INTO employer_connections VALUES(?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET company=excluded.company,career_url=excluded.career_url',(key,row['company'],row['url'],time.time()))
   slug='submitted-'+db.digest(key)[:20]
   c.execute("INSERT INTO employer_directory(slug,name,career_host,source_key,status,last_checked,job_count) VALUES(?,?,?,?,?,?,?) ON CONFLICT(slug) DO UPDATE SET source_key=excluded.source_key,status=excluded.status,last_checked=excluded.last_checked,job_count=excluded.job_count",(slug,row['company'],urlsplit(row['url']).hostname,key,'connected',time.time(),len(jobs)))
  sources.NAMES[key]=row['company']
 else:
  db.execute("UPDATE employer_submissions SET status='rejected',admin_note=?,reviewed=?,reviewed_by=? WHERE id=? AND status='pending'",(data.note,time.time(),person['id'],identity))
 return {'status':'approved' if data.action=='approve' else 'rejected'}
