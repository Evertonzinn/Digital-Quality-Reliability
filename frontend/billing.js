'use strict';
const $=s=>document.querySelector(s);
const esc=s=>String(s??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=n=>new Intl.NumberFormat(locale(),{style:'currency',currency,currencyDisplay:'code'}).format(n/100);
const date=n=>n==null?t('Sem vencimento'):new Intl.DateTimeFormat(locale(),{dateStyle:'short',timeZone:'UTC'}).format(new Date(n*1000))+' UTC';
const states={LOCAL:'Local (legado)',TRIAL:'Experimental',ACTIVE:'Ativo',PAST_DUE:'Inadimplente',CANCELLED:'Cancelado',EXPIRED:'Expirado'};
let session;let currency='BRL';
const locale=()=>session?.locale||'pt-BR';
const t=key=>globalThis.DQR_I18N?.[key]?.[locale()]??key;

async function api(path){const r=await fetch(path,{headers:session?.organization?{'X-DQR-Organization':session.organization}:{}});if(r.status===401||r.status===409){location.replace('/');throw Error('Sessão encerrada.')}const data=await r.json();if(!r.ok)throw Error(data.error||'Falha na consulta.');return data}
function table(headers,rows){return '<div class="table-wrap"><table><thead><tr>'+headers.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(x=>'<td>'+esc(x)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>'}
function panel(title,body){return '<section class="panel"><div class="panel-head"><h2>'+esc(title)+'</h2></div>'+body+'</section>'}
function render(d){if(d.currency!=null&&!['BRL','USD','EUR'].includes(d.currency))throw Error('Unsupported currency');currency=d.currency??'BRL';const c=d.contract;const metrics=[[t('Plano'),c.plan],[t('Estado'),t(states[c.effective_state]||c.effective_state)],[t('Monitores ativos'),d.active_monitors+' / '+c.monitor_limit],[t('Tentativas HTTPS')+' · '+d.month_utc,d.attempts+' / '+(c.check_limit??t('Sem quota comercial'))]];$('#billing-content').innerHTML='<div class="metrics">'+metrics.map(([k,v])=>'<div class="metric"><small>'+esc(k)+'</small><div class="num" style="font-size:19px">'+esc(v)+'</div></div>').join('')+'</div>'+panel(t('Contrato vigente'),table([t('Mensalidade de referência'),t('Vencimento exclusivo'),t('MRR contratado'),t('ARR anualizado')],[[money(c.price_cents),date(c.ends_at),money(d.contracted_mrr_cents),money(d.contracted_arr_cents)]]))+panel(t('Catálogo experimental'),table([t('Plano'),t('Mensalidade'),t('Monitores ativos'),t('Quota HTTPS mensal')],d.catalog.map(p=>[p.code,money(p.price_cents),p.monitor_limit,p.check_limit])))+panel(t('Histórico de contratos'),table([t('Revisão'),t('Plano'),t('Estado'),t('Vencimento')],d.history.map(h=>[h.revision,h.plan,t(states[h.state]||h.state),date(h.ends_at)])));}
async function refresh(){try{$('#status').textContent=t('Carregando…');render(await api('/api/billing'));$('#status').textContent=''}catch(e){$('#status').textContent=e.message}}
$('#refresh').addEventListener('click',refresh);
(async()=>{try{session=await api('/api/auth/session');if(session.role!=='ADMIN'||session.client_id!=null){location.replace('/');return}await refresh()}catch(e){$('#status').textContent=e.message}})();
