"""Recheck candidate and enabled public feeds. Separates feed verification from crawl completeness.

No account data, resumes or database tokens are read by this tool.
"""
import argparse,asyncio,json,sys
from pathlib import Path
from datetime import datetime,timezone
import httpx
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from app import sources,source_cache
from app.models import Filters

async def main():
    p=argparse.ArgumentParser();p.add_argument('--source');p.add_argument('--all',action='store_true');p.add_argument('--limit',type=int,default=20);p.add_argument('--apply',action='store_true');args=p.parse_args()
    registry=ROOT/'data/source-registry.json';rows=json.loads(registry.read_text(encoding='utf-8'));results=[];guard=asyncio.Semaphore(2)
    chosen=[r for r in rows if (r['id']==args.source if args.source else (True if args.all else not r['active']))][:max(1,args.limit)]
    async with httpx.AsyncClient(timeout=15,follow_redirects=False,headers={'User-Agent':'JobHunt public source audit/0.5'}) as client:
        async def check(row):
            async with guard:
                now_iso=datetime.now(timezone.utc).isoformat()
                report={'id':row['id'],'name':row['name'],'last_attempt_at':now_iso,'last_verified_at':row.get('last_verified_at') or row.get('verified_at')}
                try:
                    jobs=await asyncio.wait_for(sources.fetch_board(client,row['id'],Filters(roles=[],locations=[])),45)
                    if not jobs:raise ValueError('No listings observed; keep pending until employer identity and availability can be confirmed.')
                    sample=dict(next((j for j in jobs if j.get('title')),jobs[0]))
                    if sample.get('needs_details') or (row['id'].startswith('greenhouse:') and not sample.get('published_at')):
                        await asyncio.wait_for(sources.enrich_date(client,sample),12)
                    if sample.get('needs_details') or not sample.get('description') or not sample.get('apply_url'):raise ValueError('Job detail evidence is incomplete.')
                    notices=list(getattr(jobs,'notices',[]))
                    completeness=getattr(jobs,'completeness','unknown')
                    if completeness=='unknown' and any(w in ' '.join(notices).lower() for w in ('incomplete','limit','budget','unavailable','repeated','more results','further pages')):
                        completeness='partial'
                    auth_total=getattr(jobs,'authoritative_total',None)
                    pub_avail=any(bool(j.get('published_at')) for j in jobs) or bool(sample.get('published_at'))
                    report.update(
                        status='verified',
                        identity_verified=True,
                        listing_detail_verified=True,
                        crawl_completeness=completeness,
                        failure_category=None,
                        publication_date_available=pub_avail,
                        last_verified_at=now_iso,
                        observed_count=len(jobs),
                        public_jobs_observed=len(jobs),
                        authoritative_total=auth_total,
                        evidence_url=sample['apply_url'],
                        notices=notices,
                    )
                    if args.apply:
                        row.update(
                            active=True,status='verified',verified_at=now_iso,last_verified_at=now_iso,last_attempt_at=now_iso,
                            identity_verified=True,listing_detail_verified=True,crawl_completeness=completeness,
                            failure_category=None,publication_date_available=pub_avail,
                            observed_count=len(jobs),public_jobs_observed=len(jobs),authoritative_total=auth_total,
                            evidence_url=sample['apply_url'],notices=notices,
                            reason='Public listing and sample detail verified. Crawl completeness tracked separately.'
                        )
                except (httpx.HTTPError,ValueError,TypeError,KeyError,TimeoutError) as e:
                    cat,code=source_cache.categorize_error(e)
                    reason=f'HTTP {code}' if code else type(e).__name__+': '+str(e)[:180]
                    report.update(
                        status='rate_limited' if code==429 else 'access_blocked' if code in (403,405) else 'unavailable',
                        identity_verified=bool(row.get('identity_verified',row.get('active',False))),
                        listing_detail_verified=bool(row.get('listing_detail_verified',row.get('status')=='verified')),
                        crawl_completeness='unknown',
                        failure_category=cat,
                        publication_date_available=row.get('publication_date_available'),
                        observed_count=0,
                        authoritative_total=row.get('authoritative_total'),
                        reason=reason,
                    )
                    # One failed check never disables an established connection or erases last_verified_at/saved jobs.
                    if args.apply:
                        row.update(
                            last_checked=now_iso,last_attempt_at=now_iso,failure_category=cat,
                            crawl_completeness='unknown',reason=reason,
                        )
                        if not row.get('active'):row['status']=report['status']
                results.append(report);print(json.dumps(report),flush=True)
        await asyncio.gather(*(check(r) for r in chosen))
    output=ROOT/'.local/source-audit-report.json';output.parent.mkdir(exist_ok=True);output.write_text(json.dumps(results,indent=2)+'\n',encoding='utf-8')
    if args.apply:
        temp=registry.with_suffix('.tmp');temp.write_text(json.dumps(rows,indent=2)+'\n',encoding='utf-8');temp.replace(registry)
    print(f'Checked {len(results)} feeds. Report: {output}')

if __name__=='__main__':asyncio.run(main())
