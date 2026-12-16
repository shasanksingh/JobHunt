"""Persistent, explicit connection status for every employer in the discovery directory."""
import json,re,time,unicodedata
from pathlib import Path
from . import db


def normal(value):return re.sub(r'[^a-z0-9]','',unicodedata.normalize('NFKD',value).encode('ascii','ignore').decode().lower())


def sync():
 from . import sources
 with db.connection(transactional=False) as c:
  rows=c.execute('SELECT slug,name FROM employer_directory').fetchall();names={normal(r['name']):r['slug'] for r in rows}
  updates=[];inserts=[]
  for key,name in sources.BOARDS:
   if key.startswith('headcount:'):continue
   slug=names.get(normal(name))
   if slug:updates.append((key,slug))
   else:inserts.append(('connected-'+db.digest(key)[:20],name,key))
  c.executemany("UPDATE employer_directory SET source_key=?,status=CASE WHEN status='needs_verification' THEN 'configured' ELSE status END WHERE slug=?",updates)
  c.executemany("INSERT OR IGNORE INTO employer_directory(slug,name,source_key,status) VALUES(?,?,?,'configured')",inserts)
  health=[]
  for row in c.execute('SELECT source,fetched,expires,error,retry_at FROM source_snapshots').fetchall():
   if row['error']:status='rate_limited' if '429' in row['error'] else 'unavailable'
   else:status='connected' if row['expires']>time.time() else 'needs_recheck'
   health.append((status,row['fetched'] or None,row['error'],row['source']))
  c.executemany('UPDATE employer_directory SET status=?,last_checked=?,error=? WHERE source_key=?',health)
 seed_health()


def seed_health():
 """Import historical registry evidence only for sources with no runtime health row."""
 from datetime import datetime,timezone
 registry=Path(__file__).resolve().parents[1]/'data/source-registry.json'
 def epoch(value):
  try:
   date=datetime.fromisoformat(str(value).replace('Z','+00:00'))
   return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
  except (TypeError,ValueError):return None
 rows=[]
 for item in json.loads(registry.read_text(encoding='utf-8')):
  if not item.get('active'):continue
  rows.append((item['id'],int(bool(item.get('identity_verified'))),int(bool(item.get('listing_detail_verified'))),
   item.get('crawl_completeness','unknown'),item.get('failure_category'),
   None if item.get('publication_date_available') is None else int(bool(item['publication_date_available'])),
   epoch(item.get('last_verified_at') or item.get('verified_at')),epoch(item.get('last_attempt_at')),
   item.get('observed_count',item.get('public_jobs_observed',0)),item.get('authoritative_total'),
   db.encode(['Historical registry evidence; runtime refresh status is recorded separately.']+list(item.get('notices',[])))))
 with db.connection(transactional=False) as c:
  c.executemany('INSERT OR IGNORE INTO source_health(source_key,identity_verified,listing_detail_verified,crawl_completeness,failure_category,publication_date_available,last_verified_at,last_attempt_at,observed_count,authoritative_total,notices) VALUES(?,?,?,?,?,?,?,?,?,?,?)',rows)


def record(key,count=None,error='',code=None,*,completeness='unknown',authoritative_total=None,failure_category=None,pub_available=None,identity_verified=None,listing_detail_verified=None,notices=()):
 now=time.time()
 status='rate_limited' if code==429 else 'unavailable' if error else 'connected'
 db.execute('UPDATE employer_directory SET status=?,last_checked=?,error=?,job_count=COALESCE(?,job_count) WHERE source_key=?',(status,now,error[:300],count if not error else None,key))
 id_ver=1 if identity_verified else 0 if identity_verified is False else (1 if not error else 0)
 ld_ver=1 if listing_detail_verified else 0 if listing_detail_verified is False else (1 if not error and count else 0)
 last_ver=now if not error else None
 comp=completeness if not error else 'unknown'
 fail_cat=failure_category if error else None
 pub_flag=None if pub_available is None else (1 if pub_available else 0)
 db.execute('''INSERT INTO source_health(source_key,identity_verified,listing_detail_verified,crawl_completeness,failure_category,publication_date_available,last_verified_at,last_attempt_at,observed_count,authoritative_total,notices)
  VALUES(?,?,?,?,?,?,?,?,?,?,?)
  ON CONFLICT(source_key) DO UPDATE SET
   identity_verified=MAX(source_health.identity_verified,excluded.identity_verified),
   listing_detail_verified=CASE WHEN excluded.last_verified_at IS NOT NULL THEN excluded.listing_detail_verified ELSE source_health.listing_detail_verified END,
   crawl_completeness=CASE WHEN excluded.last_verified_at IS NOT NULL THEN excluded.crawl_completeness ELSE source_health.crawl_completeness END,
   failure_category=excluded.failure_category,
   publication_date_available=COALESCE(excluded.publication_date_available,source_health.publication_date_available),
   last_verified_at=COALESCE(excluded.last_verified_at,source_health.last_verified_at),
   last_attempt_at=excluded.last_attempt_at,
   observed_count=CASE WHEN excluded.last_verified_at IS NOT NULL THEN excluded.observed_count ELSE source_health.observed_count END,
   authoritative_total=COALESCE(excluded.authoritative_total,source_health.authoritative_total),
   notices=excluded.notices''',
  (key,id_ver,ld_ver,comp,fail_cat,pub_flag,last_ver,now,count or 0,authoritative_total,db.encode(list(notices)[:10])))
