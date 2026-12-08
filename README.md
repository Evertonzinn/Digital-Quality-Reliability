# DQR — Digital Quality & Reliability | Showcase 0.2

**Estado: demonstração funcional de laboratório, não produção.** Nome de trabalho: DQR. Esta entrega preserva o motor HTTP local e revisa a interface para um workspace operacional B2B: fila de incidentes, carteira com etapas de execução, navegação sóbria e busca em tempo real.

## Apresentação imediata

Abra `index.html` diretamente no navegador. Não exige servidor nem conexão. É uma prévia de leitura com navegação, filtros, traces e exportação JSON. Os resultados foram capturados de execuções HTTP contra alvos sintéticos. Botões de mutação são desabilitados; não é uma demonstração de monitoramento ao vivo.

## Demonstração interativa local (Debian)

Requisitos: Python 3.10+ com biblioteca padrão. Sem pip, npm, Docker, Maven ou dependências externas.

```bash
python3 server.py
```

Abra **http://127.0.0.1:8095** no navegador do mesmo computador. Na primeira inicialização o sistema cria `data/dqr.sqlite3`, cinco jornadas fictícias e executa uma verificação HTTP real contra cada cenário do laboratório. O alvo HTTP sintético usa uma porta loopback aleatória e não é exposto à rede. Não configure proxy reverso, túnel ou acesso público. A demonstração não possui autenticação.

Para usar outra porta local: `python3 server.py --port 8096`. Para dados descartáveis: `python3 server.py --db /tmp/dqr-demo.sqlite3` (escolha um caminho exclusivo). Para interromper, Ctrl+C. Nenhum projeto existente é modificado.

## Roteiro para apresentar à agência

1. Abra Visão geral. Explique que os clientes são fictícios e as verificações são executadas em laboratório, por protocolo HTTP.
2. Abra as evidências da jornada Norte Digital. O formulário retorna 200, mas o destino não confirma o identificador sintético.
3. Abra Incidentes, reconheça a ocorrência. Na página Jornadas, configure Norte Digital para “Entrega correta” e execute novamente. O incidente se resolve automaticamente no laboratório. A alteração de cenário simula uma correção; não significa que a DQR corrige sites reais.
4. Crie uma jornada, selecione “Entrega duplicada” e execute. Confira os dois recibos correlacionados e a classificação. Experimente “Destino indisponível”: resultado inconclusivo, nunca sucesso.
5. Abra Relatório e exporte o JSON com os traces. Explique que um piloto real exigirá autorização, configuração e homologação do destino.

## Validação

```bash
python3 -m unittest discover -s tests -v
# opcional: se Node já estiver instalado
node --check frontend/app.js
```

A suíte verifica os seis cenários HTTP, persistência, reconhecimento e resolução, deduplicação de incidentes ativos, semântica inconclusiva, seed idempotente e fronteiras HTTP/Host/Origin/tipo de conteúdo. Testes de interface visual e navegação automatizada não foram homologados; a captura offline excedeu o timeout do ambiente. Verifique manualmente todas as telas no seu navegador local.

## Estrutura

- `server.py`: API, SQLite e execução HTTP local com trace por etapa.
- `frontend/`: interface responsiva em HTML, CSS e JS, sem dependências.
- `lab/`: destino sintético e teste de protocolo reaproveitados do laboratório 00.
- `tests/`: testes de integração e persistência.
- `make_preview.py`: regeneração da prévia offline a partir de um banco temporário; gera `index.html`.
- `index.html`: prévia estática de leitura, gerada com resultados de laboratório.

## Limites e próxima fundação

Não há login, multi-tenancy, TLS/DNS real, scheduler, notificações reais, Playwright homologado, URLs externas, CRM real, billing ou deployment. Os registros são sintéticos. O sistema não recebe dados reais. A interface é uma primeira experiência de produto, não um SLA ou certificação. SQLite e Python foram escolhidos para demonstração de baixo atrito e reaproveitamento do laboratório; não são decisão definitiva da arquitetura SaaS. O plano de produção permanece Java 21 / Spring Boot / PostgreSQL / React / workers Playwright isolados. Antes de permitir alvos externos: threat model, verificação de propriedade, isolamento de rede, SSRF, DNS rebinding, limites, auditoria e autenticação. Não publicar o backend atual.

## Rollback

O projeto é independente. Pare o processo e remova a pasta extraída se não precisar dos registros. Para preservar resultados, copie o banco somente com o processo parado e guarde-o separadamente. Não há migrations ou alterações nos demais sistemas.
