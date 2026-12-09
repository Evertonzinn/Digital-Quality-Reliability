const assert=require('node:assert/strict'), vm=require('node:vm'), fs=require('node:fs'), path=require('node:path');
const root=path.join(__dirname,'..'), catalog=JSON.parse(fs.readFileSync(path.join(root,'locales.json'),'utf8'));
function sandbox(file,session,data){
  const nodes=new Map(),el=s=>{if(!nodes.has(s))nodes.set(s,{innerHTML:'',textContent:'',disabled:false,events:{},addEventListener(n,f){this.events[n]=f}});return nodes.get(s)};
  const ctx=vm.createContext({DQR_I18N:catalog,document:{querySelector:el,documentElement:{style:{setProperty(){}}}},location:{replace(){}},fetch:async p=>({ok:true,status:200,json:async()=>p.endsWith('/session')?session:data})});
  vm.runInContext(fs.readFileSync(path.join(root,'frontend',file),'utf8'),ctx);return {ctx,el};
}
(async()=>{
  const portal=sandbox('portal.js',{client_id:1,organization:'local',locale:'de-DE'}, {brand:{name:'A & B',color:'#17365D'},client:'Cliente',monitors:[{name:'Ativo <test>',host:'example.com',state:'ACTIVE',since:'2026-12-08T00:00:00Z',summary:{success_pct:100,total:2,ok:2,failed:0,unknown:0,mean_ms:1234.5,p95_ms:1234.5},incidents:[],latest:null}]});
  const billing=sandbox('billing.js',{role:'ADMIN',organization:'local',locale:'en-US'},{currency:'BRL',contract:{plan:'START_V1',effective_state:'ACTIVE',monitor_limit:5,check_limit:10000,price_cents:29900,ends_at:null},active_monitors:0,attempts:0,month_utc:'2026-12',contracted_mrr_cents:29900,contracted_arr_cents:358800,catalog:[],history:[]});
  await new Promise(r=>setImmediate(r));
  assert.match(portal.el('#monitors').innerHTML,/Beobachtete Erfolgsquote/);assert.match(portal.el('#monitors').innerHTML,/1\.234,5 ms/);assert.match(portal.el('#monitors').innerHTML,/Ativo &lt;test&gt;/);assert.equal(portal.el('#customer').textContent,'Cliente');
  assert.match(billing.el('#billing-content').innerHTML,/Current contract/);assert.match(billing.el('#billing-content').innerHTML,/BRL\s*299\.00/);assert.doesNotMatch(billing.el('#billing-content').innerHTML,/EUR|USD/);
  console.log('Locale UI: German portal, English contract, escaped customer data and BRL preserved OK');
})().catch(e=>{console.error(e);process.exitCode=1});
