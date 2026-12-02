"""Cache public organisation favicons locally; browsers never contact the favicon service."""
import asyncio,json,re,sys
from pathlib import Path
import httpx
ROOT=Path(__file__).resolve().parents[1]
BRANDS={
 'IDFC FIRST Bank':'idfcfirstbank.com','Birdeye':'birdeye.com','EXL':'exlservice.com','SAP IT Business Systeme':'sap.com',
 'Oracle':'oracle.com','Amazon':'amazon.com','Barclays':'barclays.com','American Express':'americanexpress.com','HCLTech':'hcltech.com','JPMorgan Chase':'jpmorganchase.com','PwC':'pwc.com','Bank of America':'bankofamerica.com','Fidelity Investments':'fidelity.com','WEQ Technologies':'weqtechnologies.com','Anthropic':'anthropic.com','Databricks':'databricks.com','MongoDB':'mongodb.com','Elastic':'elastic.co','Twilio':'twilio.com','Stripe':'stripe.com','Rubrik':'rubrik.com','Okta':'okta.com','Scale AI':'scale.com','Palantir':'palantir.com','Cohere':'cohere.com','OpenAI':'openai.com','Cursor':'cursor.com','Perplexity':'perplexity.ai','Notion':'notion.so','Amadeus':'amadeus.com','Conde Nast':'condenast.com','Comcast':'comcast.com','Accenture':'accenture.com','Adobe':'adobe.com','Salesforce':'salesforce.com','Dell':'dell.com','Walmart':'walmart.com','Infosys':'infosys.com','TCS':'tcs.com','EY':'ey.com','Capgemini':'capgemini.com','Endava':'endava.com','Version 1':'version1.com','Devoteam':'devoteam.com','Eurofins':'eurofins.com','Sutherland':'sutherlandglobal.com','NielsenIQ':'nielseniq.com','Nagarro':'nagarro.com','Bosch Group':'bosch.com','Freshworks':'freshworks.com','Experian':'experian.com','Sopra Steria':'soprasteria.com','Glean':'glean.com','Zeta':'zeta.tech','Airbnb':'airbnb.com','Pinterest':'pinterest.com','Robinhood':'robinhood.com','Snowflake':'snowflake.com','Coinbase':'coinbase.com','Dropbox':'dropbox.com','Lyft':'lyft.com','Instacart':'instacart.com','Figma':'figma.com','Cloudflare':'cloudflare.com','Datadog':'datadoghq.com','Spotify':'spotify.com','Vercel':'vercel.com','Netlify':'netlify.com','GitLab':'gitlab.com','Canonical':'canonical.com','Plaid':'plaid.com','Ramp':'ramp.com','Affirm':'affirm.com','SpaceX':'spacex.com','Coupang':'coupang.com','Discord':'discord.com','Roblox':'roblox.com','Twitch':'twitch.tv','Reddit':'reddit.com','Coursera':'coursera.org','Udemy':'udemy.com','Duolingo':'duolingo.com','Asana':'asana.com','Smartsheet':'smartsheet.com','Roku':'roku.com','ServiceNow':'servicenow.com','Wise':'wise.com','Intuitive':'intuitive.com','AbbVie':'abbvie.com','Western Digital':'westerndigital.com','Avery Dennison':'averydennison.com','SGS':'sgs.com','AECOM':'aecom.com','Citi':'citigroup.com','SAP':'sap.com','HSBC':'hsbc.com','Unilever':'unilever.com','BlackRock':'blackrock.com','Microsoft':'microsoft.com','Google':'google.com','IBM':'ibm.com'}
async def main():
 folder=ROOT/'static/company-logos';folder.mkdir(exist_ok=True);metadata=json.loads((ROOT/'static/company-branding.json').read_text(encoding='utf-8')) if (ROOT/'static/company-branding.json').exists() else {};guard=asyncio.Semaphore(6)
 async with httpx.AsyncClient(timeout=15,follow_redirects=True) as client:
  async def one(name,domain):
   key=re.sub('[^a-z0-9]','',name.lower());asset=key+'.png'
   if key in metadata and (folder/metadata[key]['asset']).exists():return
   async with guard:
    try:
     r=await client.get('https://www.google.com/s2/favicons',params={'domain':domain,'sz':64});r.raise_for_status()
     if not r.content.startswith(b'\x89PNG\r\n\x1a\n') or len(r.content)>100000:return
     (folder/asset).write_bytes(r.content);metadata[key]={'asset':asset,'domain':domain,'source':'Public favicon for the organisation domain, cached locally.'}
    except httpx.HTTPError:pass
  await asyncio.gather(*(one(name,domain) for name,domain in BRANDS.items()))
 (ROOT/'static/company-branding.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8')
 print('Organisation logos cached:',len(metadata))
if __name__=='__main__':asyncio.run(main())
