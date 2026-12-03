"""Discover and verify public employer boards, never guess that a tenant works.

Examples:
  python tools/expand-sources.py --url https://example.zohorecruit.in/jobs/Careers --apply
  python tools/expand-sources.py --url-file public-career-urls.txt --apply
  python tools/expand-sources.py --discover --region India --limit 60 --apply
No resume, account database or API token is needed for public-feed verification.
"""
import argparse,asyncio,json,sys
from pathlib import Path
import httpx
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from app import discovery,enterprise,sources
from app.models import Filters


async def main():
    p=argparse.ArgumentParser();p.add_argument('--url',action='append',default=[]);p.add_argument('--url-file');p.add_argument('--discover',action='store_true');p.add_argument('--region',default='India');p.add_argument('--role',default='AI Engineer');p.add_argument('--limit',type=int,default=60);p.add_argument('--apply',action='store_true');p.add_argument('--registry',default=str(ROOT/'data/source-registry.json'));args=p.parse_args()
    registry=Path(args.registry);rows=json.loads(registry.read_text(encoding='utf-8'));existing={r['id']:r for r in rows};urls=list(args.url)
    if args.url_file:urls.extend(line.strip() for line in Path(args.url_file).read_text(encoding='utf-8').splitlines() if line.strip() and not line.startswith('#'))
    keys=[]
    for url in urls:
        try:key=enterprise.source_from_url(url)
        except ValueError:key=None
        if key:keys.append(key)
    guard=asyncio.Semaphore(4);report=[]
    async with httpx.AsyncClient(timeout=15,follow_redirects=False,headers={'User-Agent':'JobHunt public career-feed verification/1.0'}) as client:
        if args.discover:
            found,notices=await discovery.discover(client,Filters(roles=[args.role],locations=[args.region] if args.region else []));keys+=found
            for note in notices:print(note,flush=True)
        async def verify(key):
            async with guard:
                try:
                    evidence,_=await discovery.verify_candidate(client,key)
                    if args.apply:
                        old=existing.get(key,{})
                        existing[key]={**old,**evidence,'previously_configured':old.get('previously_configured',False)}
                    result={'id':key,'verified':True,'name':evidence['name'],'observed':evidence['observed_count'],'completeness':evidence['crawl_completeness']}
                except (ValueError,KeyError,TypeError,TimeoutError,httpx.HTTPError) as error:
                    result={'id':key,'verified':False,'failure':type(error).__name__}
                report.append(result);print(json.dumps(result),flush=True)
        chosen=[k for k in dict.fromkeys(keys) if not existing.get(k,{}).get('active')][:max(1,args.limit)]
        await asyncio.gather(*(verify(k) for k in chosen))
    if args.apply:
        temp=registry.with_suffix('.tmp');temp.write_text(json.dumps(sorted(existing.values(),key=lambda r:r['id']),indent=2)+'\n',encoding='utf-8');temp.replace(registry)
    output=ROOT/'.local/source-expansion-report.json';output.parent.mkdir(exist_ok=True);output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'candidates_checked':len(report),'new_verified':sum(r['verified'] for r in report),'report':str(output)}))


if __name__=='__main__':asyncio.run(main())
