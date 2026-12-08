// UI contract smoke test with a minimal DOM double; not a browser/visual test.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id,{innerHTML:'',textContent:'',style:{},addEventListener(){},showModal(){this.open=true},close(){this.open=false}});
  return elements.get(id);
};
const base={journeys:[],runs:[],incidents:[],modes:{}};
const monitors=[{host:'example.com',name:'<img src=x onerror=alert(1)>',state:'ACTIVE'},{host:'paused.com',name:'Pausa',state:'PAUSED'},{host:'archived.com',name:'Arquivo',state:'ARCHIVED'}];
const snap={monitors,hosts:['example.com'],runs:[],latest:{}};
let fail=false;const calls=[];
const context=vm.createContext({console,document:{querySelector:element,querySelectorAll:()=>[],addEventListener(){}},
  fetch:async (url,opts)=>{calls.push({url,body:opts.body?JSON.parse(opts.body):null});if(fail&&opts.method==='POST')return {ok:false,json:async()=>({error:'Domínio já cadastrado.'})};return {ok:true,json:async()=>url==='/api/state'?base:url==='/api/availability'?snap:{ok:true}}},
  setTimeout:()=>0,clearTimeout(){},FormData:class{constructor(f){this.fields=f.fields}get(k){return this.fields[k]??null}has(k){return Object.hasOwn(this.fields,k)}}});
const code=fs.readFileSync(path.join(__dirname,'../frontend/app.js'),'utf8');
vm.runInContext(code,context);
const ev=s=>vm.runInContext(s,context);
(async()=>{
  await new Promise(r=>setImmediate(r));
  ev("navigate('availability')");
  const html=element('#app').innerHTML;
  assert.match(html,/Novo monitor/);assert.match(html,/&lt;img src=x onerror=alert\(1\)&gt;/);assert.doesNotMatch(html,/<img src=x/);
  assert.match(html,/data-action="https-run" data-id="example.com"/);
  assert.doesNotMatch(html,/data-action="https-run" data-id="paused.com"/);
  assert.doesNotMatch(html,/data-action="https-run" data-id="archived.com"/);
  assert.match(html,/Monitores arquivados/);assert.match(html,/Agendar/);assert.match(html,/Manual/);
  ev('monitorForm()'); assert.match(element('#modal-body').innerHTML,/name="authorized" required/);
  ev("monitorForm(getMonitor('example.com'))");assert.match(element('#modal-body').innerHTML,/readonly/);
  ev("monitorStateForm(getMonitor('paused.com'),'ACTIVE')");assert.match(element('#modal-body').innerHTML,/name="authorized" required/);
  const err={hidden:true,textContent:''},button={disabled:false};
  context.form={id:'monitor-form',dataset:{host:''},fields:{name:'Motora',url:'https://example.com',authorized:'on'},querySelector:k=>k==='.form-error'?err:button};
  await ev('saveMonitor(form)');
  assert.deepEqual(calls.find(c=>c.url==='/api/availability/monitors').body,{name:'Motora',url:'https://example.com',authorized:true});
  assert.equal(element('#modal').open,false);assert.equal(button.disabled,false);
  ev("scheduleForm(getMonitor('example.com'))");assert.match(element('#modal-body').innerHTML,/name="interval_minutes"/);
  context.form={id:'monitor-schedule-form',dataset:{host:'example.com'},fields:{interval_minutes:'5'},querySelector:k=>k==='.form-error'?err:button};
  await ev('saveMonitor(form)');assert.deepEqual(calls.find(c=>c.url==='/api/availability/monitors/schedule').body,{host:'example.com',interval_minutes:5});
  context.form={id:'monitor-form',dataset:{host:''},fields:{name:'Motora',url:'https://example.com',authorized:'on'},querySelector:k=>k==='.form-error'?err:button};
  fail=true;ev('monitorForm()');await ev('saveMonitor(form)');assert.equal(element('#modal').open,true);assert.equal(err.hidden,false);assert.equal(err.textContent,'Domínio já cadastrado.');
  console.log('UI contract: render, escaped names, states, forms, request and error handling OK');
})().catch(e=>{console.error(e);process.exitCode=1});
