from collections import OrderedDict
from .matching import company_key

def company_page(jobs,page,size=18):
    companies=OrderedDict()
    for job in jobs:companies.setdefault(company_key(job['company']),[]).append(job)
    groups=list(companies.values())
    return {'jobs':[job for group in groups[(page-1)*size:page*size] for job in group],
            'total':len(jobs),'companies':len(groups),'total_pages':(len(groups)+size-1)//size,'page':page}
