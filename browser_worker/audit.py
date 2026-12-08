"""Run the bundled scanner in the existing, networkless browser context."""
from pathlib import Path

AXE_PATH=Path(__file__).with_name('axe.min.js')
AXE_VERSION='4.14.1'

# Only bounded data crosses the container boundary; no HTML, text content or help URLs.
EVALUATE = r'''async ({version}) => {
  const scanner = window.axe;
  if (!scanner || scanner.version !== version) throw Error('Unexpected axe version');
  const scan = scanner.run(document, {runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}, resultTypes:['violations','incomplete']});
  let timer;
  const result = await Promise.race([scan, new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('Scan timeout')),8000)})]).finally(()=>clearTimeout(timer));
  const groups=['violations','incomplete','passes','inapplicable'];
  const totals=Object.fromEntries(groups.map(k=>[k,result[k].length]));
  const severity={critical:0,serious:1,moderate:2,minor:3};
  // Selector samples can contain public markup identifiers; suppress attribute values.
  const selector = t => JSON.stringify(t).replace(/\[[^\]]*\]/g,'[atributo]').slice(0,160);
  const compact = list => list.slice().sort((a,b)=>(severity[a.impact]??4)-(severity[b.impact]??4)).slice(0,30).map(r=>({
    id:r.id,impact:r.impact,help:String(r.help).slice(0,240),nodes:r.nodes.length,
    criteria:r.tags.filter(t=>/^wcag[0-9]{3,5}$/.test(t)).slice(0,20),
    targets:r.nodes.slice(0,3).map(n=>selector(n.target))
  }));
  return {state:'SCANNED',version:result.testEngine.version,totals,violations:compact(result.violations),incomplete:compact(result.incomplete)};
}'''


def scan_page(page):
    try:
        # Evaluate the installed asset without allowing network downloads or weakening CSP.
        page.evaluate(AXE_PATH.read_text(encoding='utf-8'))
        return page.evaluate(EVALUATE, {'version':AXE_VERSION})
    except Exception:
        return {'state':'INCONCLUSIVE'}


def read_elements(page, checks):
    """Presence only; no actions, page values or text are returned."""
    results=[]
    for check in checks[:10]:
        try:
            count=page.locator('css='+check['selector']).count()
        except Exception:
            count=None
        results.append({'id':check['id'],'count':count})
    return results
