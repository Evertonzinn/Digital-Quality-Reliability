'use strict';
const $=s=>document.querySelector(s);
const esc=s=>String(s??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=n=>new Intl.NumberFormat('pt-BR',{style:'currency',currency:'BRL'}).format(n/100);
const date=n=>n==null?'Sem vencimento':new Date(n*1000).toISOString().slice(0,10)+' UTC';
const states={LOCAL:'Local (legado)',TRIAL:'Experimental',ACTIVE:'Ativo',PAST_DUE:'Inadimplente',CANCELLED:'Cancelado',EXPIRED:'Expirado'};
let session;
async function api(path){const r=await fetch(path,{headers:session?.organization?{'X-DQR-Organization':session.organization}:{}});if(r.status===401||r.status===409){location.replace('/');throw Error('Sessão encerrada.')}const data=await r.json();if(!r.ok)throw Error(data.error||'Falha na consulta.');return data}
function table(headers,rows){return '<div class="table-wrap"><table><thead><tr>'+headers.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(x=>'<td>'+esc(x)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>'}
function panel(title,body){return '<section class="panel"><div class="panel-head"><h2>'+esc(title)+'</h2></div>'+body+'</section>'}
function render(d){const c=d.contract;const metrics=[['Plano',c.plan],['Estado',states[c.effective_state]||c.effective_state],['Monitores ativos',d.active_monitors+' / '+c.monitor_limit],['Tentativas HTTPS · '+d.month_utc,d.attempts+' / '+(c.check_limit??'Sem quota comercial')]];$('#billing-content').innerHTML='<div class="metrics">'+metrics.map(([k,v])=>'<div class="metric"><small>'+esc(k)+'</small><div class="num" style="font-size:19px">'+esc(v)+'</div></div>').join('')+'</div>'+panel('Contrato vigente',table(['Mensalidade de referência','Vencimento exclusivo','MRR contratado','ARR anualizado'],[[money(c.price_cents),date(c.ends_at),money(d.contracted_mrr_cents),money(d.contracted_arr_cents)]]))+panel('Catálogo experimental',table(['Plano','Mensalidade','Monitores ativos','Quota HTTPS mensal'],d.catalog.map(p=>[p.code,money(p.price_cents),p.monitor_limit,p.check_limit])))+panel('Histórico de contratos',table(['Revisão','Plano','Estado','Vencimento'],d.history.map(h=>[h.revision,h.plan,states[h.state]||h.state,date(h.ends_at)])));}
async function refresh(){try{$('#status').textContent='Carregando…';render(await api('/api/billing'));$('#status').textContent=''}catch(e){$('#status').textContent=e.message}}
$('#refresh').addEventListener('click',refresh);
(async()=>{try{session=await api('/api/auth/session');if(session.role!=='ADMIN'||session.client_id!=null){location.replace('/');return}await refresh()}catch(e){$('#status').textContent=e.message}})();
