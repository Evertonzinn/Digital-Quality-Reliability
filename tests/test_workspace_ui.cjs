// Dashboard data and navigation contract; no network, database or browser dependencies.
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const nodes=new Map(),el=id=>{if(!nodes.has(id))nodes.set(id,{innerHTML:'',textContent:'',style:{},scrollTop:0,addEventListener(){}});return nodes.get(id)};
const snap={monitors:[],latest:{},runs:[],run_count:0,https_incidents:{items:[],active_count:0}},base={journeys:[],runs:[],incidents:[],modes:{}};
const ctx=vm.createContext({console,document:{querySelector:el,querySelectorAll:()=>[],addEventListener(){}},fetch:async url=>({ok:true,json:async()=>url==='/api/state'?base:snap}),setTimeout:()=>0,clearTimeout(){}});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../frontend/app.js'),'utf8'),ctx);const ev=s=>vm.runInContext(s,ctx);
(async()=>{
 await new Promise(r=>setImmediate(r));let html=el('#app').innerHTML;assert.match(html,/Nenhum monitor ativo/);assert.match(html,/Últimos resultados 2xx[\s\S]*?<div class="num ">—<\/div>/);assert.doesNotMatch(html,/100%/);
 snap.monitors=[{host:'a.example',name:'<img src=x>',state:'ACTIVE'},{host:'b.example',name:'B',state:'ACTIVE'},{host:'c.example',name:'C',state:'PAUSED'},{host:'d.example',name:'D',state:'ARCHIVED'}];
 snap.latest={'a.example':{status:'OK',duration_ms:170,created_at:'2026-12-08T00:00:00Z'},'c.example':{status:'OK',duration_ms:200,created_at:'2026-12-08T00:00:00Z'}};snap.run_count=123;
 ev('render()');html=el('#app').innerHTML;assert.match(html,/Últimos resultados 2xx[\s\S]*?<div class="num ">1 \/ 1<\/div>/);assert.match(html,/Monitores ativos[\s\S]*?<div class="num ">2<\/div>/);assert.match(html,/Medições armazenadas[\s\S]*?<div class="num ">123<\/div>/);assert.match(html,/&lt;img src=x&gt;/);assert.doesNotMatch(html,/<img src=x>/);assert.doesNotMatch(html,/c\.example|d\.example/);
 let nav=el('#nav');assert.match(nav.innerHTML,/Monitoramento/);assert.match(nav.innerHTML,/Qualidade digital/);assert.match(nav.innerHTML,/Laboratório/);assert.doesNotMatch(nav.innerHTML,/data-nav="maintenance"/);
 nav.scrollTop=85;ev('render()');assert.equal(nav.scrollTop,85);ev("sessionInfo={role:'ADMIN'};render()");assert.match(nav.innerHTML,/data-nav="maintenance"/);assert.equal(nav.scrollTop,85);
 console.log('Workspace UI: real metrics, missing data, escaped names, navigation groups and scroll preservation OK');
})().catch(e=>{console.error(e);process.exitCode=1});
