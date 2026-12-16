"""Short-lived shared employer snapshots, backoff and reusable verified job details."""
import asyncio,hashlib,json,time,zlib
import httpx
from . import db,sources,enterprise,employers

TTL=600
LOCKS={}


def categorize_error(error):
    if isinstance(error,httpx.HTTPStatusError):
        code=error.response.status_code
        if code==429:return 'rate_limited',code
        if code in (401,403,405):return 'access_blocked',code
        return 'unavailable',code
    if isinstance(error,ValueError):
        msg=str(error).lower()
        if any(w in msg for w in ('unexpected','absent','recognized','schema','payload','identifier','matching')):return 'schema_changed',None
    return 'unavailable',None


def key_for(source,filters):
    if source.startswith('headcount:'):
        query=json.dumps({k:v for k,v in filters.model_dump(mode='json').items() if k in ['roles','locations','companies','workplace','date_mode','lookback_days','date_from','date_to','include_related']},sort_keys=True)+':full-records-v2'
    elif source.startswith(('greenhouse:','lever:','ashby:','zoho:','recruitee:','breezy:','workable:')):query=''
    else:query=json.dumps({'roles':filters.roles,'locations':filters.locations,'include_related':filters.include_related,'inventory':getattr(filters,'inventory',False),'coverage':'public-portals-v3'},sort_keys=True)
    if getattr(filters,'checkpoint',None):query+=':checkpoint:'+json.dumps(filters.checkpoint,sort_keys=True)
    return hashlib.sha256((source+query).encode()).hexdigest()


async def fetch(client,source,filters):
    cooldown=await asyncio.to_thread(db.query,'SELECT error FROM source_snapshots WHERE source=? AND retry_at>? ORDER BY retry_at DESC LIMIT 1',(source,time.time()))
    if cooldown:raise ValueError(cooldown[0]['error']+' Waiting before retrying this source.')
    key=key_for(source,filters)
    lock=LOCKS.setdefault(key,asyncio.Lock())
    async with lock:
        rows=await asyncio.to_thread(db.query,'SELECT * FROM source_snapshots WHERE cache_key=?',(key,));row=rows[0] if rows else None;now=time.time()
        if row and row['retry_at']>now :raise ValueError(row['error']+' Waiting before retrying this source.')
        if row and row['payload'] and row['expires']>now:
            try:
                obj=json.loads(zlib.decompress(row['payload']))
                result=enterprise.Listings({j['id']:j for j in obj['jobs']}.values(),obj['notices'],completeness=obj.get('completeness','unknown'),authoritative_total=obj.get('authoritative_total'),pages_completed=obj.get('pages_completed'),truncated=obj.get('truncated',False),checkpoint=obj.get('checkpoint'))
                result.cached=True;result.as_of=row['fetched'];return result
            except (zlib.error,ValueError,KeyError,TypeError):
                # Corrupt public cache data must trigger a fresh fetch, not hide the feed.
                await asyncio.to_thread(db.execute,'UPDATE source_snapshots SET payload=NULL,expires=0 WHERE cache_key=?',(key,))
        try:
            result=await asyncio.wait_for(sources.fetch_board(client,source,filters),timeout=75 if getattr(filters,'inventory',False) else 30)
        except asyncio.CancelledError:raise
        except (httpx.HTTPError,ValueError,TimeoutError) as error:
            cat,code=categorize_error(error)
            response=error.response if isinstance(error,httpx.HTTPStatusError) else None
            delay=300 if code==429 else 900 if code in (403,405) else 60
            if response is not None:
                try:delay=max(delay,min(3600,int(response.headers.get('Retry-After','0'))))
                except ValueError:pass
            note=f'Employer returned HTTP {code}.' if code else 'Employer source temporarily unavailable.'
            await asyncio.to_thread(employers.record,source,error=note,code=code,failure_category=cat)
            await asyncio.to_thread(db.execute,'INSERT INTO source_snapshots(cache_key,source,fetched,expires,payload,error,retry_at) VALUES(?,?,0,0,NULL,?,?) ON CONFLICT(cache_key) DO UPDATE SET error=excluded.error,retry_at=excluded.retry_at',(key,source,note,now+delay))
            raise
        notices=getattr(result,'notices',[])
        completeness=getattr(result,'completeness','unknown')
        if completeness=='unknown' and any(w in ' '.join(notices).lower() for w in ('incomplete','limit','budget','unavailable','repeated','more results','further pages')):
            completeness='partial'
        authoritative_total=getattr(result,'authoritative_total',None)
        pages_completed=getattr(result,'pages_completed',None)
        truncated=bool(getattr(result,'truncated',completeness=='partial'))
        checkpoint=getattr(result,'checkpoint',None)
        deduped=enterprise.Listings({j['id']:j for j in result}.values(),notices,completeness=completeness,authoritative_total=authoritative_total,pages_completed=pages_completed,truncated=truncated,checkpoint=checkpoint)
        pub_avail=any(bool(j.get('published_at')) for j in deduped) if deduped else None
        has_inline_detail=any(not j.get('needs_details') and j.get('description') for j in deduped) if deduped else False
        # Inventory owns the cumulative count across queue/page continuations.
        if not getattr(filters,'inventory',False):
            await asyncio.to_thread(employers.record,source,count=len(deduped),completeness=completeness,authoritative_total=authoritative_total,pub_available=pub_avail,identity_verified=True,listing_detail_verified=has_inline_detail,notices=notices)
        obj={'jobs':list(deduped),'notices':notices,'completeness':completeness,'authoritative_total':authoritative_total,'pages_completed':pages_completed,'truncated':truncated,'checkpoint':checkpoint}
        payload=zlib.compress(json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode(),3)
        await asyncio.to_thread(db.execute,'INSERT INTO source_snapshots VALUES(?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET fetched=excluded.fetched,expires=excluded.expires,payload=excluded.payload,error=excluded.error,retry_at=0',(key,source,now,now+TTL,payload,'',0))
        wrapped=enterprise.Listings(deduped,notices,completeness=completeness,authoritative_total=authoritative_total,pages_completed=pages_completed,truncated=truncated,checkpoint=checkpoint);wrapped.cached=False;wrapped.as_of=now;return wrapped


def details(job,cache=None):
    rows=([cache[job['id']]] if job['id'] in cache else []) if cache is not None else db.query('SELECT data,last_seen FROM jobs WHERE id=?',(job['id'],))
    if not rows or rows[0]['last_seen']<time.time()-TTL:return False
    cached=json.loads(rows[0]['data'])
    if cached.get('needs_details') or not cached.get('description'):return False
    if cached.get('updated_at')!=job.get('updated_at'):return False
    if cached.get('title')!=job.get('title'):return False
    if job.get('published_at') and cached.get('published_at') and job['published_at']!=cached['published_at']:return False
    job.update(cached);return True


def blocked(job):return bool(db.query('SELECT job_id FROM detail_backoff WHERE job_id=? AND retry_at>?',(job['id'],time.time())))

def defer(job,seconds=120):
    db.execute('INSERT INTO detail_backoff VALUES(?,?) ON CONFLICT(job_id) DO UPDATE SET retry_at=excluded.retry_at',(job['id'],time.time()+seconds))
