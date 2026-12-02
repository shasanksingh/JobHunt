"""Public Keka feeds and Bank of America career search, with employer date evidence."""
import json,re
from urllib.parse import urljoin,urlsplit
from . import enterprise,public_sources

BOARDS=[('keka:weqtechnologies','WEQ Technologies'),('bofa:careers','Bank of America'),('workday:fmr:wd1:FidelityCareers','Fidelity Investments'),('workday:charlesschwab:wd1:ExternalSite','Charles Schwab'),('workday:usaa:wd5:USAACareers','USAA'),('workday:td:wd3:ExternalCareerSite','TD Bank'),('workday:progressive:wd5:ExternalCareers','Progressive'),('workday:statefarm:wd5:ExternalCareers','State Farm')]


def keka_base(key):
 if not re.fullmatch(r'keka:[a-z0-9][a-z0-9-]{0,61}',key) or key.split(':')[1] in ['www','app','api','help','support','cdn']:raise ValueError('Unsupported Keka employer URL.')
 return 'https://'+key.split(':')[1]+'.keka.com'


async def keka(client,key,filters):
 from .sources import NAMES,plain
 from .parsing import experience
 base=keka_base(key);r=await client.get(base+'/careers');r.raise_for_status()
 identifier=re.search(r'/ats/documents/([a-f0-9-]{36})/careerportal/',r.text,re.I)
 if not identifier:raise ValueError('Keka employer career feed identifier unavailable.')
 r=await client.get(base+'/careers/api/embedjobs/default/active/'+identifier[1]);r.raise_for_status();rows=r.json()
 if not isinstance(rows,list):raise ValueError('Unexpected Keka employer response.')
 jobs=[]
 for item in rows:
  if not str(item.get('id','')).isdigit():continue
  body=plain(item.get('description',''));locs=[]
  for loc in item.get('jobLocations',[]):
   if isinstance(loc,str):locs.append(loc)
   elif isinstance(loc,dict):locs.append(', '.join(str(loc.get(k,'')) for k in ['name','city','state','country'] if loc.get(k)))
  if not locs:
   found=re.search(r'(?im)^\s*(?:job\s+)?location\s*[:\-]\s*([^\n]{2,100})',body)
   if found:locs.append(found[1])
  exp=experience(body)
  if exp['min'] is None and re.fullmatch(r'\d+(?:\.\d+)?\s*(?:to|-)\s*\d+(?:\.\d+)?',str(item.get('experience',''))):body+='\nEmployer required experience: '+item['experience']+' years of experience.'
  job=enterprise.generic_job(key,NAMES.get(key,key.split(':')[1]),item['id'],item.get('title',''),', '.join(locs),body,base+'/careers/jobdetails/'+str(item['id']),item.get('publishedOn') or item.get('postedAt'))
  job['date_basis']='Keka employer publishedOn/postedAt; elapsed labels are not publication.';jobs.append(job)
 return enterprise.Listings(jobs,completeness='complete',authoritative_total=len(jobs),pages_completed=1,truncated=False)


async def bofa(client,key,filters):
 jobs={};offset=0;notices=[];total=None;pages=0;truncated=False;params={'start':0,'rows':100,'sort':'newest'}
 if public_sources.india_scope(filters):params.update(country='India',search='jobsByCountry')
 else:params.update(search='jobsByKeyword' if enterprise.search_term(filters) else 'getAllJobs',term=enterprise.search_term(filters))
 while True:
  params['start']=offset
  r=await client.get('https://careers.bankofamerica.com/services/jobssearchservlet',params=params);r.raise_for_status();data=r.json();rows=data.get('jobsList',[]);pages+=1
  if data.get('totalMatches') is not None:total=int(data['totalMatches'])
  for item in rows:
   path=item.get('jcrURL','')
   if not path.startswith('/en-us/job-detail/') or '..' in path:continue
   location=item.get('primaryMultiLocation') or item.get('primaryLocation') or item.get('location','')
   published=public_sources.publication(item.get('postedDate'))
   job=enterprise.generic_job(key,'Bank of America',item['jobRequisitionId'],item.get('postingTitle',''),location,'','https://careers.bankofamerica.com'+path,published,needs_details=True,country_code='IN' if item.get('country')=='India' else '',date_precision='day')
   job['date_basis']='Employer postedDate (day precision); indexedDate is not publication.';jobs[job['id']]=job
  offset+=len(rows)
  if not rows or offset>=int(data.get('totalMatches',offset)):
   if not truncated and total is not None and len(jobs)<total:notices.append(f'Bank of America returned {len(jobs)} of {total} total postings before pagination stopped.')
   break
  if offset>=1000 and not getattr(filters,'inventory',False):truncated=True;notices.append('Bank of America: first 1000 results checked; more listings may exist.');break
 return enterprise.Listings(jobs.values(),notices,completeness='partial' if truncated or notices else 'complete',authoritative_total=total,pages_completed=pages,truncated=truncated)


async def bofa_detail(client,job):
 if urlsplit(job['apply_url']).hostname!='careers.bankofamerica.com':raise ValueError('Unexpected employer detail host.')
 r=await client.get(job['apply_url']);r.raise_for_status()
 rows=enterprise.jsonld_jobs(r.text,job['source'],job['company'],job['apply_url'])
 if not rows:raise ValueError('Employer job details unavailable.')
 data=rows[0];job.update({k:v for k,v in data.items() if k not in ['id','source_id','source']});job['needs_details']=False
 return job
