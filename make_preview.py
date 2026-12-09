"""Build a read-only HTML snapshot of a fresh empty workspace."""
import json, tempfile, threading, re
from pathlib import Path
from server import Store, LabServer
ROOT=Path(__file__).resolve().parent

def main():
    lab=LabServer(); thread=threading.Thread(target=lab.serve_forever,daemon=True); thread.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'preview.sqlite3',f'http://127.0.0.1:{lab.server_port}')
            snapshot=store.snapshot()
            availability_snapshot=store.availability.snapshot()
            import conversion, portfolio
            from server import connect
            with connect(store.path) as c:
                availability_snapshot['conversion']=conversion.snapshot(c)
                availability_snapshot['portfolio']=portfolio.snapshot(c)
            availability_snapshot['browser']={'enabled':False,'runs':[],'limit':100}
            availability_snapshot['notifications']['channels']={k:False for k in availability_snapshot['notifications']['channels']}
    finally: lab.shutdown(); lab.server_close(); thread.join()
    # Do not include arbitrary user-provided values; snapshot is empty.
    data=json.dumps(snapshot,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    availability_data=json.dumps(availability_snapshot,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    js=(ROOT/'frontend/app.js').read_text(); css=(ROOT/'frontend/style.css').read_text(); html=(ROOT/'frontend/index.html').read_text()
    start=js.index('async function api('); end=js.index('\nasync function refresh',start)
    js=js[:start]+f"const offlineSnapshot={data};\nconst offlineAvailability={availability_data};\nasync function api(path,data){{if(path==='/api/state'&&data===undefined)return offlineSnapshot;if(path==='/api/availability'&&data===undefined)return offlineAvailability;throw Error('Prévia somente leitura. Execute server.py para realizar novos testes.')}}"+js[end:]
    js=js.replace("if(busy)document.querySelectorAll('[data-action]').forEach(b=>b.disabled=true)","document.querySelectorAll('[data-action]').forEach(b=>{if(['integration-','conversion-','portfolio-'].some(p=>b.dataset.action.startsWith(p))||['new','all','run','edit','ack','https-run','monitor-new','monitor-edit','monitor-pause','monitor-activate','monitor-archive','monitor-schedule','https-ack','incidents-refresh','notification-config','notification-refresh','browser-run','browser-refresh'].includes(b.dataset.action)){b.disabled=true;b.title='Disponível no laboratório local'}})")
    js=js.replace('setTimeout(pollAvailability,10000);','')
    js='\n'.join(line for line in js.split('\n') if not line.startswith("if(typeof location!=='undefined'&&location.protocol"))
    html=html.replace('<link rel="stylesheet" href="style.css">','<style>'+css+'</style>').replace('<script src="/i18n.js"></script>','').replace('<script src="app.js"></script>','<script>'+js+'</script>')
    html=html.replace('LOCAL · HTTPS','PRÉVIA · OFFLINE').replace('Ambiente local controlado','Prévia navegável · somente leitura').replace('Monitores HTTPS autorizados, verificações de leitura e recibos de teste locais. Nenhum lead é enviado automaticamente.','Workspace vazio. Para cadastrar monitores e realizar testes, execute o projeto local.').replace('Operação local','Prévia sem dados')
    target=ROOT/'index.html';target.write_text(html); print(f'Preview: {target.name}, {len(snapshot["runs"])} execuções registradas')
if __name__=='__main__':main()
