# DQR — Digital Quality & Reliability | Workspace 0.4

**Estado: versão local experimental, não produção.** Nome de trabalho: DQR. A versão 0.4 oferece gerenciamento persistente de monitores HTTPS autorizados e preserva o laboratório sintético de conversão.

## Apresentação imediata

Abra `index.html` diretamente no navegador. Não exige servidor nem conexão. É uma prévia de leitura com navegação, filtros, traces e exportação JSON. Os resultados foram capturados de execuções HTTP contra alvos sintéticos. Botões de mutação são desabilitados; a lista de monitores está vazia nessa prévia, que não realiza verificações externas.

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
node tests/test_monitor_ui.cjs
```

A suíte inclui 20 testes de Python: protocolo sintético, limites do motor HTTPS, autorização, persistência, migração de registros legados, estados do monitor, limites, API e duplo Ctrl+C. O teste Node usa um DOM simulado para verificar renderização, escape, formulários, requisições e erros. Não substitui homologação visual em navegador. Os testes de rede externa usam simulações; os dois domínios Motora foram verificados na v0.3 no notebook do operador.

## Estrutura

- `server.py`: API, SQLite e execução HTTP local com trace por etapa.
- `frontend/`: interface responsiva em HTML, CSS e JS, sem dependências.
- `lab/`: destino sintético e teste de protocolo reaproveitados do laboratório 00.
- `tests/`: testes de integração e persistência.
- `make_preview.py`: regeneração da prévia offline a partir de um banco temporário; gera `index.html`.
- `index.html`: prévia estática de leitura, gerada com resultados de laboratório.

## Monitores HTTPS — versão 0.4

1. Inicie com `python3 server.py` e abra **Disponibilidade**.
2. Clique em **Novo monitor**, informe um nome e um domínio público ou URL HTTPS na raiz (ex.: `https://seu-dominio.com.br/`). Confirme que possui autorização. O cadastro não realiza nenhuma conexão externa.
3. Clique em **Verificar** para executar uma requisição HEAD HTTPS. A última medição e o histórico serão atualizados.
4. Use **Editar** para alterar o nome. A URL permanece imutável, evitando atribuir medições de um destino a outro; para trocar de domínio, arquive o anterior e cadastre o novo.
5. **Pausar** impede novas verificações. **Arquivar** retira o monitor da lista operacional, mantendo o histórico e permitindo reativação. **Reativar** requer nova confirmação de autorização.

Os monitores são armazenados em SQLite. Não é necessário usar `--allow-host` após cadastrar pela interface. A migração aditiva cria `availability_monitors`; medições existentes em `availability_runs` são preservadas. Domínios encontrados apenas no histórico da v0.3 são importados como pausados, sem autorização registrada. Reative-os pela interface após conferir a autorização. O parâmetro legado `--allow-host` permanece disponível para cadastrar um domínio autorizado ainda inexistente; não reativa monitores previamente pausados ou arquivados.

### Restrições e segurança

- Apenas domínio DNS público ou URL `https://dominio/`, normalizado para minúsculas. Sem caminho específico, query, fragmento, porta, credencial, IP literal, nomes locais ou HTTP sem TLS.
- O backend exige confirmação booleana de autorização para criação e reativação; a confirmação é declaração do operador local, **não** verificação criptográfica de propriedade.
- Cada execução valida novamente os registros A, rejeita IPs não públicos e conecta ao IPv4 validado, sem nova resolução DNS para a conexão; TLS valida o hostname original.
- HEAD na raiz, sem redirecionamento, proxy, corpo de resposta ou submissões externas. Limite de 10 segundos por probe; uma verificação por vez; intervalo mínimo de 15 segundos por domínio, inclusive após reinício com histórico persistido.
- Limite de 20 monitores ativos, 100 cadastrados (inclusive arquivados) para novos cadastros e 10.000 medições. Histórico legado é preservado mesmo se exceder o limite de cadastro. A interface exibe as últimas 100 medições e a última de cada monitor.
- Uma única instância local por banco. Sem autenticação, isolamento de tenants, comprovação de propriedade ou isolamento de egress próprio de produção. Não exponha o servidor à rede, proxy reverso ou túnel.
- Um HTTP 2xx não comprova disponibilidade contínua, funcionamento da aplicação, CRM ou banco do destino. O monitoramento é manual; scheduler, alertas, gráficos históricos, expiração TLS, IPv6 e Playwright ficam para incrementos posteriores.

## Backup e rollback

Com o servidor parado, antes de atualizar:

```bash
mkdir -p ~/backups
cp -a data/dqr.sqlite3 ~/backups/dqr-v03-$(date +%Y%m%d-%H%M%S).sqlite3
```

Se a versão anterior for necessária, interrompa o servidor e faça checkout do commit `b2a7f148a0b6927e88dfabc3f3a424e87f199cd5` em modo detached (somente com o working tree limpo). Utilize uma **cópia** do backup da v0.3 via `--db`, em vez de apagar o banco atual; a v0.3 desconhece os estados de pausa e arquivamento. Não reautorize destinos indevidamente. A versão atual não modifica os demais sistemas. Para retornar à branch de desenvolvimento, `git switch feature/dqr-operational-workspace-v02`.

## Próximo incremento

Agendamento automático, após homologação do gerenciamento de monitores. A arquitetura atual Python/SQLite é experimental; a stack de produção continua planejada como Java 21 / Spring Boot / PostgreSQL / React / workers isolados. Sem deploy nesta etapa.
