const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const source=fs.readFileSync('static/app.js','utf8');
function context(){
 const calls=[];
 const S={user:{id:'one'},agent:{stage:'resume',filters:{roles:['Python Developer'],lookback_days:1}},filters:{roles:['Python Developer'],lookback_days:1},mode:'classic',run:{status:'complete'},view:'search'};
 const c={S,calls,defaults:{},api:async(path,options)=>{calls.push([path,options]);return {agent:S.agent}},toast:()=>{},loadJobs:async()=>calls.push(['loadJobs'])};
 for(const name of ['renderHeading','renderNav','renderFilters','renderSaved','renderChat','renderResults','renderRun'])c[name]=()=>calls.push([name]);
 vm.createContext(c);
 for(const name of ['refreshJobs','handleAction']){
  const line=source.split(/\r?\n/).find(s=>s.startsWith('async function '+name+'('));
  assert.ok(line,'Missing '+name);vm.runInContext(line,c);
 }
 return c;
}
test('Classic Refresh reloads indexed results without changing resume stage or starting a crawl',async()=>{
 const c=context();const filters=c.S.filters;await c.refreshJobs();
 assert.equal(c.calls.filter(x=>x[0]==='/classic/search'||x[0]==='/search').length,0);
 assert.equal(c.S.filters,filters);assert.equal(c.S.agent.stage,'resume');
 assert.ok(c.calls.some(x=>x[0]==='loadJobs'));
});
test('Delete agent clears saved header and reloads public catalog state',async()=>{
 const c=context();c.S.status='saved';c.S.view='tracker';c.S.jobs=[{id:'stale'}];
 await c.handleAction('delete-agent');assert.equal(c.S.agent,null);assert.equal(c.S.view,'search');assert.equal(c.S.status,'all');
 assert.ok(c.calls.some(x=>x[0]==='renderSaved'));assert.ok(c.calls.some(x=>x[0]==='loadJobs'));
});

test('Public Classic Search sends exact filters without requesting authenticated jobs',async()=>{
 const calls=[];const filters={roles:['Python Developer'],locations:['India'],lookback_days:1,experience_min:1,experience_max:3};
 const S={user:null,agent:null,mode:'classic',view:'search',status:'all',page:2,sort:'newest',matchGroup:'all',filters,jobs:[]};
 const c={S,calls,jobsLoadVersion:0,api:async(path)=>{calls.push(path);return {jobs:[{id:'public',status:'new'}],total:1,companies:1,total_pages:1}},normaliseScopeCounts:data=>({current:data.total,earlier:0}),$:()=>({children:[]}),requestAnimationFrame:()=>{},sizePanel:()=>{}};
 for(const name of ['renderRun','renderSaved','renderResults','renderHeading'])c[name]=()=>{};
 vm.createContext(c);vm.runInContext(source.split(/\r?\n/).find(s=>s.startsWith('async function loadJobs(')),c);
 await c.loadJobs();assert.equal(calls.length,1);const query=new URL('https://example.test'+calls[0]);
 assert.equal(query.pathname,'/catalog');assert.deepEqual(JSON.parse(query.searchParams.get('filters')),filters);
 assert.equal(query.searchParams.get('page'),'2');assert.equal(S.catalog,true);
});

test('Signing in preserves confirmed Classic filters instead of loading broader agent defaults',async()=>{
 const S={mode:'classic',filters:{roles:['GenAI Engineer'],lookback_days:1,experience_min:1,experience_max:3}};
 const c={S,defaults:{},api:async()=>({user:{id:'one'},sources:[],agent:{filters:{roles:[],lookback_days:7,experience_min:0,experience_max:6}}}),fetch:async()=>({ok:true,json:async()=>({})}),loadJobs:async()=>{}};
 for(const name of ['renderIdentity','renderNav','refreshReviewCount','renderMode','renderFilters','renderChat'])c[name]=()=>{};
 vm.createContext(c);vm.runInContext(source.split(/\r?\n/).find(s=>s.startsWith('async function load(')),c);
 await c.load();assert.equal(S.filters.lookback_days,1);assert.equal(S.filters.experience_max,3);
 assert.equal(S.filters.roles[0],'GenAI Engineer');
});

test('Public landing defaults browse recent indexed roles and catalog renders match tabs & quick pills',()=>{
 const S={user:null,agent:null,mode:'classic',view:'search',status:'all',page:1,sort:'fit',matchGroup:'exact',catalog:true,total:5,totalAll:7,companyCount:3,matchCounts:{exact:5,related:2},filters:{roles:['GenAI Engineer'],locations:['India'],workplace:'remote',date_mode:'days',lookback_days:1,experience_min:0,experience_max:3,companies:[],required_skills:[],preferred_skills:[],excluded_companies:[]},jobs:[],run:null,scope:'current',scopeCounts:{current:5,earlier:0}};
 const els={};
 const fakeEl=id=>(els[id]||(els[id]={innerHTML:'',value:'',hidden:false,closest:()=>({hidden:false}),classList:{add:()=>{}}}));
 const c={S,esc:v=>String(v??''),$:(sel)=>fakeEl(sel),refreshButton:()=>'<button id="refresh-jobs">Refresh</button>',counterValue:v=>String(v),searchOverview:()=>'',glyph:()=>'',inputField:()=>'',selectField:()=>'',check:()=>'',requestAnimationFrame:()=>{},sizePanel:()=>{}};
 const lines=source.split(/\r?\n/);
 vm.createContext(c);
 for(const fn of ['defaults','quickPills','renderHeading']){
  const prefix=fn==='defaults'?'const defaults=':'function '+fn+'(';
  const found=lines.find(s=>s.startsWith(prefix));
  assert.ok(found,'Missing '+fn);vm.runInContext(found,c);
 }
 const loadedDefaults=vm.runInContext('defaults',c);
 assert.equal(loadedDefaults.roles.length,0);
 assert.equal(loadedDefaults.lookback_days,30);
 c.renderHeading();
 assert.ok(els['#view-heading'].innerHTML.includes('data-match-group="related"'));
 assert.ok(els['#view-heading'].innerHTML.includes('Related AI/ML 2'));
 const pills=c.quickPills(S.filters);
 assert.ok(pills.includes('data-quick-filter="remote" aria-pressed="true"'));
 assert.ok(pills.includes('data-quick-filter="india" aria-pressed="true"'));
 assert.ok(pills.includes('data-quick-filter="reset"'));
});
