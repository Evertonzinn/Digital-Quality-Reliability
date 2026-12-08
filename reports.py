"""Read-only, point-in-time HTTPS report. No secrets, network probes or synthetic data."""
import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from xml.sax.saxutils import escape
from availability import hostname
from history import summarize, WINDOWS
from performance import PHASES, timing_values, complete, stats, diagnosis
from transport import expiry
from accessibility import normalize_audit

PHASE_LABELS = dict(zip(PHASES, ('DNS local', 'Conexão TCP', 'Negociação TLS', 'Cabeçalhos HTTP')))


def report_data(availability, host, hours, now=None, *, customer_username=None):
    host = hostname(host)
    if type(hours) is not int or hours not in WINDOWS:
        raise ValueError('Período inválido. Use 1h, 24h, 7d ou 30d.')
    end = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    start = end - timedelta(hours=hours)
    lo, hi = start.isoformat(), end.isoformat()
    with availability.connect(availability.db) as c:
        c.execute('BEGIN')
        from portal import brand, scopes
        branding=brand(c) if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='portal_brand'").fetchone() else {'name':'Digital Quality & Reliability','color':'#17365D'}
        scope=None
        if customer_username is not None:
            _,allowed=scopes(c,customer_username,host)
            if not allowed: raise KeyError('Monitor não encontrado')
            scope=allowed[0]
        monitor = c.execute('SELECT host,name,state FROM availability_monitors WHERE host=?', (host,)).fetchone()
        if not monitor:
            raise KeyError('Monitor não encontrado')
        rows = [dict(r) for r in c.execute('''SELECT r.id,r.created_at,r.status,r.http,r.duration_ms,r.source,t.evidence
            FROM availability_runs r LEFT JOIN availability_transport t ON r.id=t.run_id
            WHERE r.host=? AND r.created_at>=? AND r.created_at<=? ORDER BY r.created_at,r.id''', (host,lo,hi))]
        incidents = [dict(r) for r in c.execute('''SELECT i.id,i.kind,i.severity,i.first_run,f.created_at first_at,a.created_at confirmed_at,z.created_at resolved_at
            FROM https_incidents i JOIN availability_runs f ON f.id=i.first_run
            JOIN availability_runs a ON a.id=i.confirmed_run LEFT JOIN availability_runs z ON z.id=i.resolved_run
            WHERE i.host=? AND a.created_at<=? AND (z.created_at IS NULL OR z.created_at>=?) ORDER BY a.created_at DESC,i.id DESC''', (host,hi,lo))]
        if scope:
            rows=[r for r in rows if r['id']>scope['after_run'] and r['created_at']>scope['since']]
            incidents=[i for i in incidents if i['first_at']>scope['since'] and i['first_run']>scope['after_run']]
            browser_row=c.execute('SELECT id,created_at,status,evidence FROM browser_runs WHERE host=? AND created_at>=? AND created_at<=? AND id>? AND created_at>? ORDER BY created_at DESC,id DESC LIMIT 1',(host,lo,hi,scope['after_browser'],scope['since'])).fetchone()
        else:
            browser_row = c.execute('SELECT id,created_at,status,evidence FROM browser_runs WHERE host=? AND created_at>=? AND created_at<=? ORDER BY created_at DESC,id DESC LIMIT 1', (host,lo,hi)).fetchone()
    audit = None
    if browser_row:
        try:
            evidence=json.loads(browser_row['evidence'])
            raw=evidence.get('accessibility')
            # Persisted worker data already normalized; revalidate without upgrading partial results.
            if isinstance(raw,dict) and raw.get('state') in ('SCANNED','PARTIAL'):
                scan=normalize_audit({**raw,'state':'SCANNED'}, browser_row['status']=='RENDERED' and raw['state']=='SCANNED')
            else: scan=normalize_audit(None if isinstance(raw,dict) and raw.get('state')=='NOT_RUN' else raw,False)
        except (ValueError,TypeError,AttributeError): scan=normalize_audit({},False)
        audit=dict(run_id=browser_row['id'],observed_at=browser_row['created_at'],**scan)
    tls = None
    latest_tls_attempt = None
    for r in rows:
        try:
            evidence = json.loads(r.pop('evidence') or '{}')
            if not isinstance(evidence, dict): evidence = {}
        except (ValueError, TypeError):
            evidence = {}
        r['timings'] = timing_values(evidence.get('timings'))
        if r['status']=='TLS_ERROR': latest_tls_attempt = r['id']
        cert = evidence.get('tls')
        if isinstance(cert,dict):
            try:
                # Historical evidence only; not a fresh TLS validation.
                tls = dict(observed_at=r['created_at'], run_id=r['id'], issuer=str(cert['issuer'])[:2048], protocol=str(cert['protocol'])[:80], not_after=cert['not_after'], **expiry(cert['not_after'],end))
                latest_tls_attempt = r['id']
            except (KeyError, ValueError, TypeError, OverflowError): pass
    valid = [r for r in rows if complete(r)]
    bucket_count = WINDOWS[hours]
    buckets = [[] for _ in range(bucket_count)]
    for r in rows:
        idx = min(bucket_count-1, int((datetime.fromisoformat(r['created_at'])-start).total_seconds()*bucket_count/(hours*3600)))
        buckets[idx].append(r)
    for i in incidents:
        if i['resolved_at'] and i['resolved_at']>hi: i['resolved_at']=None
    return dict(monitor=dict(monitor), branding=branding, customer_since=scope['since'] if scope else None, start=lo, end=hi, hours=hours, summary=summarize(rows),
        buckets=[summarize(b) for b in buckets], phases={k:stats([r['timings'][k] for r in valid]) for k in PHASES},
        complete_count=len(valid), diagnosis=diagnosis(rows), tls=tls,
        tls_failure_after=bool(tls and latest_tls_attempt!=tls['run_id']),
        accessibility=audit, incident_count=len(incidents), incidents=incidents[:20], recent=list(reversed(rows[-15:])))


def pdf_report(data):
    # Optional dependency: missing PDF support must not stop monitoring.
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
    from reportlab.graphics.shapes import Drawing, Rect
    from portal import valid_brand, DEFAULT_BRAND
    branding=valid_brand(**data.get('branding',DEFAULT_BRAND))
    navy, muted, line = map(colors.HexColor, (branding['color'],'#526477','#D9E2EC'))
    styles=getSampleStyleSheet()
    styles.add(ParagraphStyle(name='DQRTitle',fontName='Helvetica-Bold',fontSize=24,leading=28,textColor=navy,spaceAfter=10))
    styles.add(ParagraphStyle(name='DQRBody',fontName='Helvetica',fontSize=9.5,leading=14,textColor=colors.HexColor('#243448'),spaceAfter=6,splitLongWords=1))
    styles.add(ParagraphStyle(name='DQRHeading',parent=styles['DQRBody'],fontName='Helvetica-Bold',fontSize=13,leading=17,textColor=navy,spaceBefore=13,spaceAfter=7,keepWithNext=True))
    styles.add(ParagraphStyle(name='DQRSmall',parent=styles['DQRBody'],fontSize=8,leading=11,spaceAfter=0,textColor=muted))
    styles.add(ParagraphStyle(name='DQRCell',parent=styles['DQRSmall'],textColor=colors.HexColor('#243448')))
    styles.add(ParagraphStyle(name='DQRHeader',parent=styles['DQRCell'],fontName='Helvetica-Bold',textColor=colors.white))
    story=[]
    def p(value,style='DQRBody'):
        return Paragraph(escape(str(value)).replace('\n','<br/>'),styles[style])
    def add(value,style='DQRBody'): story.append(p(value,style))
    def section(value): add(value,'DQRHeading')
    def tbl(headers,rows,widths):
        cells=[[p(v,'DQRHeader') for v in headers]]+[[p(v,'DQRCell') for v in r] for r in rows]
        t=Table(cells,colWidths=widths,repeatRows=1,hAlign='LEFT')
        t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),navy),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#F3F6FA')]),('VALIGN',(0,0),(-1,-1),'TOP'),('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7),('LINEBELOW',(0,0),(-1,-1),.3,line)]))
        story.append(t)
    def fmt(v,unit=''): return 'Não medido' if v is None else f'{v:g}{unit}'
    def stamp(v): return datetime.fromisoformat(v).strftime('%d/%m/%Y %H:%M:%S')+' UTC' if v else 'Não confirmado'
    m,s=data['monitor'],data['summary']
    add(branding['name'],'DQRSmall')
    add('Relatório de confiabilidade digital','DQRTitle')
    add(m['name']+' | '+m['host'])
    add('Período: '+stamp(data['start'])+' a '+stamp(data['end']),'DQRSmall')
    if data.get('customer_since'): add('Portal do cliente: somente observações posteriores à vinculação em '+stamp(data['customer_since'])+'.','DQRSmall')
    section('01  /  Resumo executivo')
    tbl(['Indicador','Resultado'], [('Sucesso observado',fmt(s['success_pct'],'%')),('Medições totais',str(s['total'])),('Sucessos / falhas / indefinidos',f"{s['ok']} / {s['failed']} / {s['unknown']}"),('Latência média / P95 (2xx)',fmt(s['mean_ms'],' ms')+' / '+fmt(s['p95_ms'],' ms')),('Incidentes HTTPS no período',str(data['incident_count']))],[245,250])
    add('A taxa de sucesso considera apenas medições conclusivas. Não é uptime temporal, SLA ou comprovação de disponibilidade global.','DQRSmall')
    section('02  /  Cobertura observada')
    drawing=Drawing(495,23); n=len(data['buckets']); w=495/n
    for i,b in enumerate(data['buckets']):
        color='#C9D3DF' if not b['total'] else '#B64040' if b['failed'] else '#B87924' if b['unknown'] else '#287C60'
        drawing.add(Rect(i*w,3,max(1,w-1.5),15,fillColor=colors.HexColor(color),strokeColor=None))
    story.append(drawing)
    add('Verde: sucessos; vermelho: falha; amarelo: indefinido; cinza: sem medições. '+str(sum(not b['total'] for b in data['buckets']))+' de '+str(n)+' faixas sem dados. Faixas podem conter lacunas internas.','DQRSmall')
    section('03  /  Performance HTTPS')
    add(f"{data['complete_count']} medições 2xx com todas as fases disponíveis.")
    tbl(['Fase','Mediana','P95'],[(PHASE_LABELS[k],fmt(v['median_ms'],' ms'),fmt(v['p95_ms'],' ms')) for k,v in data['phases'].items()],[245,125,125])
    d=data['diagnosis']; labels={'INSUFFICIENT':'Amostras insuficientes','DEGRADED':'Sinal de degradação recorrente','NO_SUSTAINED_SIGNAL':'Sem sinal recorrente pelos critérios atuais'}
    add('Diagnóstico: '+labels[d['state']]+'. Baseline: '+fmt(d['baseline_ms'],' ms')+'. Cabeçalhos completos não equivalem a TTFB exato.','DQRSmall')
    story.append(PageBreak())
    section('04  /  Certificado TLS')
    cert=data['tls']
    if cert:
        add('Último certificado validado no período: '+stamp(cert['observed_at'])+' (medição #'+str(cert['run_id'])+').')
        tbl(['Campo','Evidência'],[('Emissor',cert['issuer']),('Protocolo',cert['protocol']),('Expiração',stamp(cert['not_after'])),('Dias restantes na emissão',str(cert['days_remaining'])),('Classificação',{'VALID':'Normal','WARNING':'Atenção','CRITICAL':'Crítico','EXPIRED':'Expirado'}[cert['risk']])],[145,350])
        if data['tls_failure_after']: add('Atenção: houve falha TLS posterior à última validação registrada.')
        add('Não é uma validação em tempo real; refere-se ao certificado observado pelo monitor.','DQRSmall')
    else: add('Sem certificado validado no período. Nenhuma conclusão sobre validade atual.')
    section('05  /  Incidentes HTTPS')
    add(f"{data['incident_count']} ocorrência(s) confirmada(s) com interseção no período. Exibindo até 20 mais recentes.",'DQRSmall')
    if data['incidents']:
        tbl(['ID / tipo','Confirmação (UTC)','Recuperação confirmada (UTC)'],[(f"#{i['id']} / {'Latência' if i['kind']=='LATENCY' else 'HTTPS'} / {'Alta' if i['severity']=='HIGH' else 'Moderada'}",stamp(i['confirmed_at']),stamp(i['resolved_at'])) for i in data['incidents']],[125,185,185])
    else: add('Nenhum incidente confirmado no período; ausência de incidente não comprova ausência de falhas.')
    section('06  /  Recomendações condicionais')
    rec=[]
    if not s['total'] or any(not b['total'] for b in data['buckets']): rec.append('Ampliar a cobertura de medições e manter o agente de monitoramento em execução.')
    if s['failed']: rec.append('Investigar as falhas observadas e correlacionar horários com logs de rede, proxy e aplicação.')
    if d['state']=='DEGRADED' or (s['p95_ms'] is not None and s['p95_ms']>=1000): rec.append('Investigar a latência por fase e correlacionar com logs de CDN, proxy e aplicação; causa raiz não determinada.')
    if cert and cert['risk']!='VALID': rec.append('Verificar o processo de renovação do certificado e confirmar a validade com nova medição.')
    if data['tls_failure_after']: rec.append('Investigar a falha TLS posterior à última validação.')
    if not cert: rec.append('Coletar novas evidências TLS antes de avaliar expiração.')
    if not rec: rec.append('Manter monitoramento periódico; os dados não demonstram necessidade de ação específica pelos critérios atuais.')
    for i,r in enumerate(rec,1): add(f'{i}. {r}')
    story.append(PageBreak())
    section('07  /  Evidências recentes')
    add('Até 15 medições recentes do período, identificáveis no histórico da DQR.','DQRSmall')
    if data['recent']:
        tbl(['ID / origem','Data (UTC)','Resultado','HTTP','ms'],[(f"#{r['id']} / {r['source']}",stamp(r['created_at']),r['status'],r['http'] if r['http'] is not None else '-',r['duration_ms']) for r in data['recent']],[100,155,130,55,55])
    else: add('Nenhuma medição registrada no período.')
    section('08  /  Acessibilidade digital')
    audit=data.get('accessibility')
    if audit and audit.get('totals'):
        add('Última renderização no período: #'+str(audit['run_id'])+' · '+stamp(audit['observed_at'])+' · axe-core '+audit['version']+'.')
        add('Auditoria parcial: a página mediada possui limitações de renderização.' if audit['state']=='PARTIAL' else 'Auditoria executada na página mediada; não comprova conformidade.')
        counts=audit['totals']
        tbl(['Indicador','Regras'], [('Com violações detectadas',counts['violations']),('Exigem revisão manual',counts['incomplete']),('Aprovadas automaticamente',counts['passes']),('Não aplicáveis',counts['inapplicable'])],[345,150])
        impact={'critical':'Crítico','serious':'Alto','moderate':'Moderado','minor':'Baixo','unknown':'Indefinido'}
        if audit['violations']:
            add('Até 10 regras com violações, priorizadas por impacto. Consulte os detalhes no painel.','DQRSmall')
            tbl(['Regra / recomendação (axe-core)','Impacto','Elementos'],[(r['id']+' — '+r['help'],impact[r['impact']],r['nodes']) for r in audit['violations'][:10]],[345,85,65])
        add('Revisar manualmente os achados em navegador convencional, inclusive contraste, navegação por teclado e tecnologias assistivas. Zero violações detectadas não comprova conformidade WCAG.','DQRSmall')
    else:
        add('Sem auditoria de acessibilidade verificável na última renderização do período. Nenhuma conclusão de conformidade.')
    section('Metodologia e limites')
    add('Requisições HEAD na raiz HTTPS de um domínio autorizado, a partir de um único ponto de observação. As medições HEAD não avaliam renderização, conversão, acessibilidade, segurança ofensiva, TTFB exato ou Core Web Vitals. A seção de acessibilidade, quando disponível, usa uma renderização separada e mediada, sem recursos de terceiros. Os dados não constituem certificação, SLA ou laudo de causa raiz. Nenhum teste adicional foi disparado para gerar este relatório.','DQRSmall')
    out=BytesIO()
    def footer(canvas,doc):
        canvas.saveState(); canvas.setStrokeColor(line); canvas.line(50,43,545,43)
        canvas.setFont('Helvetica',8);canvas.setFillColor(muted); canvas.drawString(50,29,'Relatório de observações HTTPS  |  v0.18'); canvas.drawRightString(545,29,f'Página {doc.page}'); canvas.restoreState()
    SimpleDocTemplate(out,pagesize=A4,leftMargin=50,rightMargin=50,topMargin=46,bottomMargin=55,title='Relatório de confiabilidade digital',author=branding['name']).build(story,onFirstPage=footer,onLaterPages=footer)
    return out.getvalue()
