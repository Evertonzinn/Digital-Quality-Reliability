# DQR — Digital Quality & Reliability | Workspace 0.16

**Estado: versão local experimental, não produção. A partir da v0.16 a API exige login.** Nome de trabalho: DQR. A versão 0.15 inclui monitores HTTPS, diagnóstico, alertas, relatórios, renderização experimental, verificações funcionais de leitura e carteira local de clientes. O laboratório sintético é separado das medições reais.

## Acesso obrigatório a partir da v0.16

Antes de iniciar o servidor pela primeira vez, crie uma conta de administração no banco existente:

```bash
python3 -B server.py --create-user admin --role ADMIN
python3 -B server.py
```

A senha (12–128 caracteres) é solicitada sem eco. Nenhum usuário ou senha padrão é criado. Acesse http://127.0.0.1:8095 e autentique-se. Não apague o banco nem a chave de integrações. Use `--mfa` no comando de criação para ativar TOTP; cadastre a chave apresentada no aplicativo autenticador e confirme um código antes de criar a conta.


## Apresentação imediata

Abra `index.html` diretamente no navegador. Não exige servidor nem conexão. É uma prévia de leitura com navegação, filtros, traces e exportação JSON. A prévia começa vazia, sem jornadas, monitores, execuções ou incidentes. Botões de mutação são desabilitados; ela não realiza verificações externas.

## Demonstração interativa local (Debian)

Requisitos: Python 3.10+. Para integrações persistentes e seus testes, instale `python3-cryptography` pelo gerenciador de pacotes Debian. Sem npm, Docker ou Maven.

```bash
python3 server.py
```

Abra **http://127.0.0.1:8095** no navegador do mesmo computador. Na primeira inicialização o sistema cria apenas a estrutura vazia de `data/dqr.sqlite3`. Nenhum dado fictício é carregado e nenhuma verificação é executada automaticamente. Bancos existentes são preservados. O alvo HTTP sintético usa uma porta loopback aleatória e não é exposto à rede. Não configure proxy reverso, túnel ou acesso público. A demonstração não possui autenticação.

Para usar outra porta local: `python3 server.py --port 8096`. Para dados descartáveis: `python3 server.py --db /tmp/dqr-demo.sqlite3` (escolha um caminho exclusivo). Para interromper, Ctrl+C. Nenhum projeto existente é modificado.

## Começar do zero

Com o servidor parado, inicie com um arquivo SQLite novo e exclusivo:

```bash
mkdir -p data
python3 -B server.py --db "data/dqr-clean-$(date +%Y%m%d-%H%M%S).sqlite3"
```

Isso mantém o banco anterior intacto. Use o mesmo caminho nas próximas inicializações. Para remover somente os caches Python do projeto, com o servidor parado: `find . -type d -name __pycache__ -prune -exec rm -rf {} +` e `find . -type f -name '*.pyc' -delete`. Use `python3 -B` para não gerar bytecode em disco. As respostas HTTP do painel usam `Cache-Control: no-store`.

As fixtures sintéticas permanecem apenas no código de teste e laboratório, não no banco inicial ou na prévia. Jornadas de conversão continuam experimentais e podem ser criadas manualmente.

## Validação

```bash
python3 -m unittest discover -s tests -v
# opcional: se Node já estiver instalado
node --check frontend/app.js
node tests/test_monitor_ui.cjs
```

A suíte inclui 21 testes de Python: protocolo sintético, limites do motor HTTPS, autorização, persistência, migração de registros legados, estados do monitor, limites, API e duplo Ctrl+C. O teste Node usa um DOM simulado para verificar renderização, escape, formulários, requisições e erros. Não substitui homologação visual em navegador. Os testes de rede externa usam simulações; os dois domínios Motora foram verificados na v0.3 no notebook do operador.

## Estrutura

- `server.py`: API, SQLite e execução HTTP local com trace por etapa.
- `frontend/`: interface responsiva em HTML, CSS e JS, sem dependências.
- `lab/`: destino sintético e teste de protocolo reaproveitados do laboratório 00.
- `tests/`: testes de integração e persistência.
- `make_preview.py`: regeneração da prévia offline a partir de um banco temporário; gera `index.html`.
- `index.html`: prévia estática de leitura, sem dados.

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
- Um HTTP 2xx não comprova disponibilidade contínua, funcionamento da aplicação, CRM ou banco do destino. O monitoramento pode ser manual ou recorrente; alertas, gráficos históricos, expiração TLS, IPv6 e Playwright ficam para incrementos posteriores.

## Backup e rollback

Com o servidor parado, antes de atualizar:

```bash
mkdir -p ~/backups
cp -a data/dqr.sqlite3 ~/backups/dqr-v03-$(date +%Y%m%d-%H%M%S).sqlite3
```

Se a versão anterior for necessária, interrompa o servidor e faça checkout do commit `b2a7f148a0b6927e88dfabc3f3a424e87f199cd5` em modo detached (somente com o working tree limpo). Utilize uma **cópia** do backup da v0.3 via `--db`, em vez de apagar o banco atual; a v0.3 desconhece os estados de pausa e arquivamento. Não reautorize destinos indevidamente. A versão atual não modifica os demais sistemas. Para retornar à branch de desenvolvimento, `git switch feature/dqr-operational-workspace-v02`.

## Próximo incremento

Histórico gráfico e disponibilidade medida, após homologação do agendamento. A arquitetura atual Python/SQLite é experimental; a stack de produção continua planejada como Java 21 / Spring Boot / PostgreSQL / React / workers isolados. Sem deploy nesta etapa.

## Incremento 0.5 — agendamento automático

Em Disponibilidade, use **Agendar** em um monitor ativo ou pausado. Selecione manual, 1, 5, 15, 30 ou 60 minutos. A primeira execução ocorre após o intervalo. Monitores anteriores e novos iniciam em modo manual: não há autorização implícita de recorrência. O scheduler roda no processo Python, sem depender do navegador. Fechar o navegador não o interrompe; desligar o computador, suspender ou parar o processo interrompe as verificações. Após reinício, uma execução vencida por monitor é elegível, sem reproduzir as demais execuções perdidas.

Cada monitor tem intervalo e próxima execução persistidos. Uma verificação manual também reinicia a contagem do intervalo. Pausar ou arquivar suspende a agenda; reativar com autorização restaura o intervalo, com nova contagem. A origem manual/automática consta no histórico. A página Disponibilidade consulta o estado a cada 10 segundos quando não há formulário aberto ou ação em andamento. A execução segue o motor HTTPS existente e seu limite de 10 segundos por probe. Há uma execução concorrente por instância; o scheduler revalida estado e vencimento dentro do mesmo lock. Intervalos são a partir da conclusão da última execução, não SLA. O teto existente de 10.000 verificações continua vigente e suspende o agendamento quando alcançado; nenhum histórico é excluído.

Migração SQLite aditiva: tabela `availability_schedules` e coluna `source` em `availability_runs`, com registros anteriores classificados como manuais. Faça backup com o servidor parado antes de atualizar. Para rollback use uma cópia do backup pré-0.5 com o commit `ee6a024a626b7e3ea4681c4e7ba67d8037a895c1`; não use a v0.4.1 para executar o mesmo banco se houver agendamento ativo. Uma única instância por banco; não execute processos concorrentes. Não há garantia exactly-once após falha abrupta entre a requisição e a persistência.

Os 29 testes Python incluem oito testes do scheduler (rede externa simulada). Teste de contrato Node verifica o formulário de agendamento. Homologação externa e visual deve ser realizada no notebook. Jornadas de conversão continuam sintéticas.

## Incremento 0.6 — histórico HTTPS

Acesse **Histórico HTTPS**, escolha um monitor e período (1h, 24h, 7d ou 30d). Atualize para consultar todas as medições armazenadas no período, não apenas as últimas 100 do painel. As últimas 100 são exibidas em tabela. Taxa de sucesso = OK / (OK + HTTP_ERROR + TLS_ERROR + NETWORK_ERROR + TIMEOUT). REDIRECT, BLOCKED e INCONCLUSIVE são indefinidos, excluídos do denominador; sem resultados conclusivos não há percentual. Latência mínima, média, máxima e P95 (posto mais próximo) incluem somente respostas 2xx; duração inclui DNS, conexão e TLS. Faixas sem medição ficam cinza; não representam uptime nem downtime. Vermelho indica pelo menos uma falha, amarelo indica indefinido sem falha, verde indica apenas sucessos observados, não cobertura integral. Não há inferência de uptime temporal, SLA ou disponibilidade global. Atualização do histórico é manual. Nenhuma migração de dados ou alteração no agendador. Limite global de 10 mil medições permanece; retenção será tratada separadamente. Para rollback, use a versão 0.5 (mesmo esquema) com backup feito com o processo parado.

## Incremento 0.7 — TLS e DNS Intelligence

Abra **TLS e DNS** e selecione um monitor. A coleta ocorre na mesma verificação HTTPS manual ou agendada, sem requisições adicionais. Após atualizar, execute uma nova verificação autorizada: medições legadas permanecem intactas, mas não têm os novos metadados. A tabela aditiva `availability_transport` vincula evidência à execução por FK; a inserção ocorre na mesma transação da medição. Nenhuma carga automática de dados.

O painel exibe o certificado folha validado pelo contexto TLS padrão (cadeia e hostname), emissor, titular, datas de validade, protocolo negociado e fingerprint SHA-256. Validade restante calculada no momento da consulta em UTC: expirado (<=0s), crítico (até 7 dias), atenção (até 30 dias), válido acima de 30 dias. Dias inteiros por piso. O último certificado validado é distinguido de falhas posteriores; não se desativa validação para obter um certificado inválido. Erros de validação de certificado registrados quando disponíveis. A validade temporal de certificado anterior não garante validade do certificado atualmente servido.

DNS mostra o conjunto de IPv4 públicos retornados pelo resolvedor local, não um levantamento autoritativo de todos os RRsets. A conexão permanece pinada ao IP aprovado, com SNI e validação do hostname. Não consulta AAAA, MX, TXT, NS ou CNAME explicitamente. Mudanças no conjunto observado ou fingerprint geram histórico informativo, não incidentes automáticos; rotação CDN/certificado pode ser legítima. A última tentativa e a data da última evidência são distintas. Até 50 mudanças exibidas; total calculado sobre todas as medições retidas. Limite de 10 mil verificações, escopo local, sem autenticação ou SLA. Nenhuma porta adicional.

Backup antes do update com servidor parado. Rollback: use uma cópia do backup pré-0.7 com o commit `a3465c0e0fdf766749566ccd982e44f15d0b095f`. Próximo incremento: Incident Detection Engine.

## Incremento 0.8 — Incident Detection Engine

Incidentes HTTPS reais separados das jornadas sintéticas. A detecção ocorre na mesma transação SQLite da medição, sem requisições adicionais. Não há backfill: somente medições novas após a atualização contam para os limiares.

- Falha HTTPS: duas falhas consecutivas (HTTP_ERROR, TLS_ERROR, NETWORK_ERROR ou TIMEOUT); severidade alta. Recuperação: duas respostas 2xx consecutivas.
- Latência: três respostas 2xx consecutivas com duração >= 1000 ms; severidade moderada. Recuperação: duas respostas 2xx consecutivas abaixo de 800 ms. A faixa intermediária interrompe a sequência. O limiar é fixo neste incremento, não baseline adaptativa.
- Redirecionamentos, bloqueios, inconclusivos e falhas de observação interrompem a sequência aplicável. Uma falha de rede local não comprova indisponibilidade global. Lacunas maiores que 15 min no modo manual ou max(120 s, 2 intervalos + 30 s) no modo recorrente reiniciam a contagem. Mudanças de estado/agenda reiniciam sequências, sem resolver incidentes.
- Reconhecer muda OPEN para ACK; não encerra incidentes. Recuperação confirmada encerra automaticamente. Histórico de abertura, confirmação, última medição e recuperação é preservado. O intervalo observado entre evidências não mede downtime.
- A tela Incidentes consulta os últimos 200, priorizando ativos, com contagens totais. Não envia notificações externas. O limite de 10 mil medições continua válido.

Migração aditiva (`https_incidents`, `https_streaks`). Faça backup com o servidor parado. Para rollback, use uma cópia do backup anterior com o commit `ce6a2492ac204bbde8de209680c0660a5b1aba58`. O servidor segue local, uma instância por banco, sem autenticação.

Validação adicional: `python3 -B -m unittest discover -s tests -v` e, se Node estiver disponível, `node tests/test_incident_ui.cjs`.


## Incremento 0.9 — Notification Engine

Abertura e recuperação de incidentes HTTPS reais geram eventos em uma outbox SQLite, na mesma transação do incidente, somente para os canais habilitados no monitor. Não há envio retroativo; habilitar durante um incidente pode gerar apenas a recuperação futura. Jornadas sintéticas nunca alimentam a fila. A instalação permanece vazia e não envia nada por padrão.

### Configurar canais (opcional)

Os destinos são globais para o operador local e não são definidos pela interface. Um monitor pode habilitar cada canal separadamente. As variáveis abaixo são exemplos; configure somente canais desejados. Reinicie o processo após definir ou alterar as variáveis. Não coloque tokens, senhas ou destinos privados no Git, no histórico de comandos ou em capturas. Para segredos, use leitura silenciosa. Se usar um arquivo de ambiente local protegido, ele não é carregado automaticamente por Python; exporte as variáveis de modo seguro antes da inicialização.

**Telegram**: crie um bot autorizado via BotFather, inicie a conversa com ele (ou conceda acesso ao grupo autorizado), obtenha o chat ID por um fluxo autorizado e configure:

```bash
read -rsp 'Token do bot: ' DQR_TELEGRAM_TOKEN; echo
export DQR_TELEGRAM_TOKEN
read -rp 'Chat ID: ' DQR_TELEGRAM_CHAT
export DQR_TELEGRAM_CHAT
python3 -B server.py
```

**E-mail**: utilize um provedor SMTP com TLS implícito na porta 465 e credenciais de aplicação, com remetente e destinatário autorizados. Não há SMTP sem TLS. Na v0.9.1, a porta 587 com STARTTLS obrigatório também é suportada; um destinatário por monitor/canal.

```bash
export DQR_SMTP_HOST='smtp.seu-provedor.com'
export DQR_SMTP_FROM='alertas@seu-dominio.com'
export DQR_SMTP_TO='responsavel@seu-dominio.com'
read -rp 'Usuário SMTP: ' DQR_SMTP_USER
export DQR_SMTP_USER
read -rsp 'Senha de aplicação SMTP: ' DQR_SMTP_PASSWORD; echo
export DQR_SMTP_PASSWORD
python3 -B server.py
```

**Webhook**: configure uma URL HTTPS pública autorizada, sem query, fragmento, credenciais ou porta alternativa, e um segredo aleatório de pelo menos 32 caracteres compartilhado com o receptor.

```bash
read -rp 'URL HTTPS do receptor: ' DQR_WEBHOOK_URL
export DQR_WEBHOOK_URL
read -rsp 'Segredo HMAC: ' DQR_WEBHOOK_SECRET; echo
export DQR_WEBHOOK_SECRET
python3 -B server.py
```

O receptor deve verificar `X-DQR-Signature: sha256=<hex>` com HMAC-SHA256 do corpo HTTP bruto e deduplicar pelo `Idempotency-Key`/`event_id`, inclusive em casos de retry. Deve responder 2xx somente após aceitar a mensagem; não seguir redirecionamentos. O payload contém domínio, evento, ID, timestamp e evidência do incidente; não inclui credenciais, dados de clientes nem corpos de respostas do site monitorado.

### Homologação

1. Em **Notificações**, verifique se o canal aparece configurado. O indicador valida formato/presença, não credenciais nem conectividade.
2. Em um monitor ativo, selecione **Configurar → Habilitar / reconfirmar**, marque autorização e confirme.
3. Escolha **Enviar teste real**. Confirme o envio. O worker processa a fila em segundo plano e a página atualiza aproximadamente a cada 10 segundos.
4. Confira a mensagem no destino e abra os detalhes da notificação. O estado `ACCEPTED` significa aceite do provedor, não prova de leitura, entrega final ou SLA.
5. Incidentes confirmados e recuperações posteriores serão enfileirados automaticamente. Não provoque indisponibilidade de sistemas de produção para testar. Use o botão de teste ou os testes automatizados.

### Confiabilidade e limites

- Worker local separado do agendador, um envio por vez, timeout global de 20 segundos em subprocesso. Não há I/O externo na transação da medição. O shutdown pode aguardar o término de um envio em curso.
- Chave única por incidente/evento/canal; identificador estável em tentativas; fila persistente e ordenação por monitor/canal. Desabilitar ou pausar/arquivar cancela pendências, não interrompe um envio já reclamado. Alteração de destino exige reconfirmação e não redireciona eventos antigos.
- Até três tentativas para rejeição explícita recuperável (SMTP 4xx e HTTP 429 compatível com backoff). Intervalos de 60 e 120 segundos; se Retry-After exceder o backoff ou não for interpretável, registra falha em vez de ignorá-lo. Falhas de transporte, 5xx HTTP e interrupção após claim ficam como entrega incerta e não são reenviadas automaticamente. Claim interrompido torna-se incerto após 60 segundos; fila com mais de 24 horas é cancelada. Não prometemos exactly-once externo.
- Requisições de entrega usam DNS IPv4 público validado e fixado, TLS com validação de hostname e sem redirects. Segredos apenas no ambiente do processo; API não retorna tokens, senhas, endereços de entrega ou hashes de rota. O banco e as exportações continuam contendo dados operacionais; proteja-os. Uma única instância local por banco, sem autenticação e sem publicação externa.
- Testes explícitos limitados a um por monitor/canal a cada minuto e 20 por hora no total. A interface exibe as últimas 100 notificações e tentativas associadas. Retenção automática permanece pendente. Nenhum provedor externo foi usado nos testes automatizados; homologue as credenciais no próprio notebook.

```bash
python3 -B -m unittest discover -s tests -v
node --check frontend/app.js
for f in tests/*.cjs; do node "$f"; done
```

**Rollback:** com o servidor parado, guarde uma cópia do banco anterior à atualização. Para voltar à v0.8, use o commit anterior e uma cópia do backup. Não restaure uma outbox anterior e reinicie a v0.9 com credenciais habilitadas sem revisar pendências: restaurar um estado antigo pode reenviar eventos já aceitos externamente. A migração é aditiva. Nenhuma dependência nova.

## Incremento 0.9.1 — Integrações pela interface

No Debian, instale a biblioteca criptográfica do sistema (se ainda não instalada): `sudo apt install python3-cryptography`. Verifique `python3 -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM'`. Inicie normalmente com `python3 -B server.py`.

1. Acesse **Notificações → Configurações de integrações**. Na linha do monitor, clique em Configurar no canal Telegram, E-mail SMTP ou Webhook HTTPS.
2. Preencha todos os campos. O Telegram recebe token do bot e Chat ID. SMTP aceita porta 465 (TLS implícito) ou 587 (STARTTLS obrigatório). Webhook exige URL HTTPS pública e segredo de no mínimo 32 caracteres. Não cole segredos em chats, logs ou commits.
3. Confirme a autorização e salve. Não ocorre nenhum envio neste momento. Depois, em **Preferências por monitor → Configurar**, habilite o canal e solicite **Enviar teste real**. O histórico mostra o resultado do provedor.
4. Para trocar o destino/segredo, clique Substituir e informe novamente todos os campos. Salvar desabilita o canal e cancela a fila antiga. Um envio já em curso pode terminar para o destino original, nunca para o novo. Reative explicitamente.

A migração cria uma tabela aditiva, sem dados de demonstração. AES-256-GCM com nonce aleatório e AAD por monitor/canal/revisão. A chave de 32 bytes é criada automaticamente no primeiro cadastro, em `<caminho-do-banco>.key` (padrão `data/dqr.sqlite3.key`), com modo 0600 e proprietário local. O backend não retorna credenciais nem destinos na API. Senhas precisam ser reinformadas ao editar. Faça backup separado e protegido da chave e do banco; a perda da chave impede leitura das integrações, sem fallback para a rota legada. Não compartilhe a chave ou a base. Um processo com acesso ao usuário do servidor e aos dois arquivos consegue descriptografar; isso não substitui autenticação, KMS ou isolamento de produção.

Variáveis de ambiente anteriores continuam compatíveis somente quando não existe integração específica para o monitor/canal. As rotas já habilitadas por ambiente não são migradas nem ativadas automaticamente pela nova configuração. As credenciais do job são capturadas na mesma transação que o claim e entregues ao subprocesso por stdin, não pela linha de comando.

A versão permanece local sem autenticação, não exponha porta ou túnel. Para rollback, pare o processo, preserve banco e chave; revise a fila antes de qualquer restauração, pois estados antigos podem reenviar mensagens já aceitas. A v0.9 não reconhece as novas credenciais. Nenhum provedor externo foi acionado durante os testes.


## Incremento 0.10 — Browser Execution Engine (experimental)

A seção Browser permite renderizar manualmente a raiz HTTPS de monitores ativos e autorizados, com screenshot, presença de `body`, contagem de erros JavaScript, erros HTTP e bloqueios. O Chromium roda sem rede, sem montagens do host, sem credenciais, como usuário não-root e com sandbox habilitado. O intermediário no host aceita somente GET HTTPS da mesma origem, valida DNS público IPv4 e fixa o IP, valida TLS, não segue redirects, não envia cookies nem credenciais e limita recursos, volume e duração. Recursos externos, service workers e métodos diferentes de GET não são suportados. GET pode ter efeitos no servidor mal projetado: use apenas páginas públicas de sua propriedade ou expressamente autorizadas. O resultado é uma renderização mediada e não mede Core Web Vitals, velocidade de uma sessão normal, login, formulários ou entrega de leads.

O recurso fica desligado por padrão. Para homologação em um notebook com Docker funcionando (preferencialmente rootless), execute a partir da raiz do projeto:

```bash
docker build -t dqr-browser:0.10 browser_worker
```

Utilize o perfil seccomp oficial do Playwright, compatível com sandbox Chromium, conforme https://playwright.dev/python/docs/docker. Salve o arquivo em `~/dqr-seccomp.json`, confira sua origem e inicie:

```bash
DQR_BROWSER_ENABLED=1 DQR_BROWSER_SECCOMP="$HOME/dqr-seccomp.json" python3 -B server.py
```

Não execute com sudo, `--privileged`, `--network host`, `--no-sandbox` ou perfil seccomp desabilitado. O acesso ao daemon Docker pode equivaler a privilégios elevados; não exponha a DQR a outros usuários ou redes. O ambiente precisa ter Docker e suporte ao sandbox do Chromium. Se o worker não iniciar, o resultado será inconclusivo; o motor HTTPS permanece independente. O módulo não foi homologado em contêiner neste ambiente de desenvolvimento.

Na interface, abra **Browser**, escolha o monitor ativo, confirme a autorização e execute. Uma renderização por vez, até 60 segundos de processamento (mais limpeza), 60 solicitações ao broker, 2 MiB por recurso, orçamento de 16 MB de dados codificados, 768 MiB de RAM e 1 CPU por contêiner. Limite de 100 execuções persistidas, sem exclusão automática. Screenshots PNG até 1,5 MB, armazenados no SQLite; proteja os backups. O worker é experimental e não está liberado para produção ou sites não confiáveis.

## Incremento 0.11 — Performance Intelligence

A seção **Performance** utiliza as medições HEAD HTTPS dos monitores existentes, sem solicitações adicionais e sem Docker. Cada nova execução registra DNS IPv4 (resolução local), TCP (conexão), TLS (handshake validado) e envio HEAD até os cabeçalhos completos. Fases interrompidas ficam ausentes, não zero. A fase de cabeçalhos não é TTFB exato; o total inclui custos locais não atribuídos. Não mede renderização, Core Web Vitals nem comprova causa raiz ou desempenho do servidor de origem.

Os metadados ficam no JSON de evidências existente, sem alterar o esquema. Medições antigas continuam válidas para histórico HTTPS, mas não são retroativamente decompostas. A API de leitura `/api/availability/performance?host=example.com&hours=24` aceita 1, 24, 168 ou 720 horas. Estatísticas usam somente respostas 2xx com as quatro fases. Degradação é um sinal diagnóstico: três medições completas consecutivas no período acima de ambos os limites (+50% e +200 ms), em relação à mediana de 10–30 amostras completas anteriores; falhas e evidência ausente interrompem a sequência. Não altera o motor de incidentes. Sem inferência sobre períodos não observados.

Atualize com `git pull --ff-only`, mantenha o banco e a chave local, execute `python3 -B -m unittest discover -s tests -v` e `python3 -B server.py`. Faça novas verificações autorizadas e abra Performance. Nenhuma dependência nova.


## Incremento 0.12 — Professional Reports

Instale a dependência opcional para PDF no Debian: `sudo apt install python3-reportlab`. O monitoramento permanece funcional sem ela. Em **Relatório**, selecione monitor e período e clique em Baixar relatório PDF. A API `/api/reports/https.pdf?host=example.com&hours=24` retorna um PDF gerado em memória, sem salvar arquivos no servidor ou realizar novas requisições. O relatório usa uma transação de leitura consistente, apenas dados reais HTTPS do monitor selecionado, com timestamps UTC. Não inclui credenciais, screenshots, jornadas sintéticas ou dados de outros monitores.

A taxa de sucesso é amostral, não uptime temporal. Faixas sem dados ficam cinza; a decomposição usa medições completas 2xx. TLS é a última validação no período, não uma confirmação atual. Incidentes são os confirmados até o fim do intervalo e que intersectam o período. A listagem limita-se aos 20 incidentes e 15 medições mais recentes, com totais explícitos. Recomendações são condicionais, sem afirmações de causa raiz. A versão permanece local e sem autenticação. Não há migração de esquema. Para rollback, pare o processo e retorne à versão anterior preservando banco e chave.

## Incremento 0.13 — Accessibility Intelligence (experimental)

A mesma renderização manual autorizada executa axe-core 4.14.1 (asset local da imagem Docker) com regras etiquetadas WCAG 2.0/2.1 A/AA e 2.2 AA. O painel **Acessibilidade** mostra regras com violações, revisão manual, impacto, quantidade de elementos e amostras de seletores. O PDF inclui somente a auditoria da última renderização do monitor dentro do período escolhido, sem executar testes adicionais. Não há migração destrutiva: os resultados são guardados no JSON da renderização existente.

**Atualize a imagem do navegador:** a versão anterior 0.10 não contém o scanner. O motor HTTPS não depende desta imagem. Use Docker instalado e um perfil seccomp oficial do Playwright conforme a seção 0.10. Construa e faça o smoke test offline antes de habilitar:

```bash
docker build -t dqr-browser:0.14 browser_worker
docker run --rm --init --network=none --ipc=private --cap-drop=ALL \
  --security-opt=no-new-privileges --security-opt="seccomp=$HOME/dqr-seccomp.json" \
  --read-only --user=pwuser --memory=768m --cpus=1 --pids-limit=128 --shm-size=128m \
  --tmpfs=/tmp:rw,nosuid,nodev,size=256m,mode=1777 --env=HOME=/tmp \
  --entrypoint python dqr-browser:0.14 -I /opt/dqr/selftest.py
DQR_BROWSER_ENABLED=1 DQR_BROWSER_SECCOMP="$HOME/dqr-seccomp.json" python3 -B server.py
```

O smoke test precisa detectar `button-name` e `image-alt` em HTML sintético offline. Não use `--no-sandbox`, `--privileged` ou rede host para contornar falhas. Depois, abra Acessibilidade, selecione um monitor ativo e autorizado e confirme a execução. Navegadores permanecem opt-in; a análise não adiciona novas requisições externas deliberadas, mas o scanner pode provocar solicitações de recursos pelo broker já limitado.

Limites: uma raiz HTTPS por teste, viewport desktop, renderização mediada sem recursos externos, sem login, sem navegação por teclado ou avaliação humana. Bloqueios, erros de renderização ou captura incompleta tornam o resultado parcial; falha de auditoria é inconclusiva, e ausência de dados nunca vira zero violações. Contagens são de regras (não de critérios distintos); até 30 regras de cada grupo, três seletores amostrais por regra. Não armazena HTML ou conteúdo textual dos elementos; seletores públicos podem conter identificadores, por isso são limitados e atributos são mascarados. O resultado não é prova contra manipulação deliberada pelo site nem certificação legal/WCAG. Para clientes reais, validar achados manualmente. O build e o smoke test Docker precisam ser executados em ambiente compatível; os testes locais de protocolo não os substituem.

## Incrementos 0.14 / 0.15 — Conversões e carteira local

- Conversões: cadastrar até 10 seletores CSS simples por monitor. A renderização autorizada da raiz HTTPS avalia somente presença dos elementos, não visibilidade, cliques, preenchimento, login ou envio. Resultados de renderização parcial são inconclusivos. O histórico pertence à configuração existente no momento da execução. Arquivar um seletor não remove evidências antigas. O worker permanece desabilitado por padrão. Reconstruir a imagem como `dqr-browser:0.14` e repetir o smoke test offline com o perfil seccomp antes de habilitar.
- Desafios de entrega: a DQR gera um identificador e token aleatório com validade de 15 minutos. Apenas o hash do token fica no banco. A interface exibe o token uma vez. Não é disparada nenhuma requisição de conversão, lead ou evento publicitário. O operador deve integrar um adaptador **local, autorizado e instrumentado para testes**, que registre o recibo somente depois de observar o evento no destino. Repetição do mesmo `event_id` é idempotente; IDs distintos para o mesmo desafio indicam mais de um recibo. Ausência de recibo não comprova perda de lead. O recibo comprova a declaração de quem detém o token, não a origem independente do CRM. Pausar/arquivar o monitor cancela desafios ainda vigentes. O endpoint não é público; não abrir túnel ou proxy para ele.
- Contrato local: `POST http://127.0.0.1:8095/api/conversion/receipt`, `Content-Type: application/json`, corpo `{"id":"<id do desafio>","token":"<token temporário>","event_id":"<id estável do evento de teste>"}`. Enviar pelo adaptador local somente após observar entrega. Não colocar o token em logs, argumentos de shell, código, URLs, analytics ou histórico Git. O limite é 20 eventos por desafio e 1.000 desafios no workspace. O token não aparece no snapshot ou relatório.
- Clientes: cadastro, vínculo/reatribuição de monitores, desvinculação e arquivamento. A atribuição é administrativa e não altera a identidade do histórico do domínio. Clientes não têm contas próprias, permissões ou isolamento. Um relatório por domínio continua disponível; white-label e portal ficam para a arquitetura multi-tenant.
- Próximos bloqueadores: homologar Chromium/axe e adaptador real em ambiente separado, autenticação/RBAC/isolamento em todas as consultas e workers, retenção de dados, quota/billing e controles de produção. Não publicar este servidor local na internet.

### Preparação para retenção (0.17, manutenção offline)

O limite global de 10.000 verificações permanece. `python3 -B retention.py --days 90` é somente diagnóstico. Para liberar registros antigos, **somente após encerrar o servidor**, revisar a contagem e guardar a chave `data/dqr.sqlite3.key` separadamente, use `python3 -B retention.py --days 90 --apply --backup /caminho/protegido/dqr-antes.sqlite3` com um caminho inexistente. O script faz backup consistente do SQLite, verifica integridade, mantém as últimas medições e as referências dos incidentes, streaks e notificações, e remove apenas medições HTTPS elegíveis e seus metadados de transporte. A operação é transacional; não executa VACUUM nem apaga outros históricos. Uma retenção executada reduz o histórico disponível para relatórios; o backup permanece para recuperação. Não há exclusão automática. Para restaurar, pare o servidor, preserve o banco corrente, restaure o backup e utilize a mesma chave de criptografia. Não publique o arquivo de backup ou a chave.

## v0.16 — Fronteira de identidade e isolamento local

- Sessões opacas com digest SHA-256 persistido, cookie HttpOnly/SameSite=Strict, 8h de duração absoluta e 30 min sem requisições autenticadas. O polling da interface conta como atividade. Sem cookie Secure porque o serviço permanece HTTP exclusivamente no loopback.
- Senhas com scrypt, salt aleatório, limitação global persistente de 10 tentativas por janela de 5 min e resposta genérica para credenciais inválidas. O limite global é intencional para uma instância local, não um mecanismo adequado a um SaaS distribuído.
- TOTP opcional no provisionamento, segredo protegido com a chave AES-GCM local e rejeição de reutilização do passo aceito. Não há recuperação MFA self-service. Guarde a chave do autenticador com segurança.
- Papéis ADMIN (configuração e operação), OPERATOR (execução de verificações autorizadas, testes e reconhecimento de incidentes, desafios/recibos), VIEWER (consulta). Todos podem sair. Contas são provisionadas apenas pelo operador local, não pelo navegador.
- Todas as mutações HTTP exigem sessão, origem local exata e token CSRF; `/api/conversion/receipt` também exige esses controles. Integrações de recibo anteriormente anônimas precisam se adaptar; não há receptor público. Exportações, screenshots e demais APIs operacionais exigem sessão. `/api/health` retorna somente UP sem dados do tenant.
- Auditoria local de login, provisionamento, mutações e solicitações de evidência; consulta ADMIN em `/api/auth/audit` (últimas 100). Não é trilha inviolável nem transacional com a operação de negócio: se o registro falhar, confira o estado antes de repetir. Não registra corpos, segredos ou query strings.

### Provisionar mais usuários / recuperar senha

```bash
python3 -B server.py --create-user operador --role OPERATOR
python3 -B server.py --create-user consulta --role VIEWER
python3 -B server.py --reset-password admin
```

A redefinição revoga sessões e preserva MFA. Para provisionar uma conta com MFA, acrescente `--mfa` ao comando `--create-user`. Não exponha o segredo TOTP ou a chave do banco.

### Organização por instância (não SaaS multi-tenant)

Cada organização pode utilizar um processo, porta, banco SQLite e arquivo `.key` próprios. Exemplo para homologação local, em terminais separados:

```bash
python3 -B server.py --db data/org-b.sqlite3 --create-user admin --role ADMIN --mfa
python3 -B server.py --db data/org-b.sqlite3 --port 8096
```

O banco padrão permanece `data/dqr.sqlite3` e a porta 8095. Sessões não são compartilhadas. Um lock de arquivo evita dois processos deste executável agendando o mesmo banco. Isso não isola organizações contra um operador do SO com acesso a ambos os arquivos, não fornece controle de quotas global, nem habilita acesso pela internet. Não execute múltiplos workers intensivos no notebook sem medir recursos. Use instâncias separadas apenas em laboratório; a arquitetura definitiva exige PostgreSQL, identidade central, autorização por tenant, isolamento dos workers e testes adversariais independentes.

### Backup e rollback

Pare o processo, faça backup do banco e da chave `.key` (se existente) em locais protegidos, antes de atualizar. As tabelas `auth_*` são aditivas, não alteram as medições. Se precisar voltar à v0.15, restaure o backup anterior e o código anterior em ambiente exclusivamente local; aquela versão não protege a API com login. Nunca exponha a v0.15 ou v0.16 publicamente.

## v0.16.1 — Organizações em um listener local (experimental)

`tenant_server.py` utiliza o catálogo local `data/organizations.sqlite3`, um único listener autenticado e bancos SQLite independentes. A organização `local` preserva `data/dqr.sqlite3`, seus usuários, histórico e chave; outras organizações usam `data/organizations/<slug>/dqr.sqlite3` e chave própria. O login seleciona a organização, a sessão é validada exclusivamente no banco correspondente e as rotas operacionais usam esse contexto, nunca parâmetros de tenant fornecidos no corpo. O mesmo nome de usuário pode existir em organizações diferentes. Cookies do servidor anterior não são reaproveitados. A troca de organização exige novo login; use perfis de navegador distintos para sessões simultâneas.

**Não é multi-tenancy definitivo de produção.** Limite experimental de três organizações, incluindo `local`; os limites existentes de monitores, execuções e usuários são por banco. Agendadores e filas são independentes; apenas uma renderização simultânea para toda a instalação. O processo e o usuário do SO ainda são compartilhados. Sem TLS público, SSO, administração web central, quotas de billing, isolamento de processos por tenant, gestão global de capacidade ou PostgreSQL. Não expor em rede.

Com o servidor parado, preserve os bancos e suas chaves em backups protegidos. Para usar a conta existente, inicie:

```bash
python3 -B tenant_server.py --list
python3 -B tenant_server.py
```

Na tela de login, informe organização `local`, usuário e senha existentes. Para criar uma organização vazia (senha solicitada sem eco), pare o servidor e execute:

```bash
python3 -B tenant_server.py --create-org agencia-b --name 'Agência B' --admin admin --mfa
python3 -B tenant_server.py --create-user operador --org agencia-b --role OPERATOR
python3 -B tenant_server.py
```

Use `--mfa` se tiver um autenticador disponível; sem a opção, a conta será criada sem TOTP. Não há cadastro público. O catálogo e as operações de provisionamento são do operador local; não há papel de superadmin na API. Bancos/links preexistentes não são adotados automaticamente, e a inicialização falha se um banco registrado estiver ausente. Se o provisionamento falhar depois de criar arquivos, eles permanecem para revisão local; não apague arquivos desconhecidos. Não executar o modo central e o modo standalone no mesmo banco simultaneamente (lock exclusivo). Credenciais globais `DQR_SMTP_*`, `DQR_TELEGRAM_*` e `DQR_WEBHOOK_*` devem ser removidas do ambiente antes de iniciar o modo central; configure integrações por monitor. As integrações criptografadas existentes permanecem válidas. Backups devem incluir o catálogo, cada banco e sua chave correspondente, armazenados com segurança; não copiar uma chave entre organizações. A restauração deve ser feita com o servidor parado. Rollback local: pare o modo central e execute `python3 -B server.py` para acessar somente a organização `local` original. Não remova o catálogo ou bancos dos demais tenants.

## v0.17 — Retenção e armazenamento por organização

O menu **Armazenamento** (ADMIN) mostra o consumo de quotas existentes, páginas SQLite alocadas/reutilizáveis, política local, medições elegíveis/protegidas e até 100 grupos de agregados diários UTC. O limiar de diagnóstico de 128 MiB não é quota de disco; não inclui WAL, backups ou chaves. O limite de 10.000 medições HTTPS brutas, 100 renderizações e 20 monitores ativos por banco permanece. Nenhum dado é removido automaticamente e nenhum novo processo é criado.

Com **todos os servidores DQR encerrados**, utilize o catálogo existente. O comando exige locks exclusivos do catálogo e do banco escolhido:

```bash
python3 -B maintenance.py --org local --inspect
python3 -B maintenance.py --org local --set-days 90
# Após revisar a contagem e preservar a chave separadamente:
mkdir -p -m 700 ~/backups/dqr
python3 -B maintenance.py --org local --apply --backup ~/backups/dqr/local-antes-$(date +%Y%m%d-%H%M%S).sqlite3
# Substitua pelo caminho efetivo criado; verifica cópia temporária e chave original:
python3 -B maintenance.py --org local --verify-backup ~/backups/dqr/local-antes-AAAAMMDD-HHMMSS.sqlite3
```

Política de 30 a 3650 dias, padrão 90; a alteração não executa exclusão. O script anterior `retention.py` também exige lock exclusivo pela CLI e agrega as amostras removidas. Não use funções Python internas de manutenção em paralelo com o servidor. A aplicação preserva última medição de cada host, incidentes, streaks e outbox. Backup SQLite consistente, sem sobrescrever, antes de apagar. Agregação e exclusão ocorrem na mesma transação; agregados incluem exclusivamente registros removidos (contagem, soma, mínimo e máximo da duração por host/dia/status). Não são combinados automaticamente com os gráficos/relatórios brutos, não preservam P95, timestamps individuais nem evidências de transporte removidas. Retenções anteriores à v0.17 não podem ser reconstruídas sem backup. Não há VACUUM automático; espaço livre interno pode ser reutilizado, mas não necessariamente devolvido ao SO.

O ensaio de recuperação cria uma cópia temporária isolada, verifica esquema, integridade e referências e tenta decifrar todos os segredos armazenados (integrações e MFA) usando a chave do banco da organização selecionada. Não promove o backup, não inicia workers, não altera o banco ativo, não prova identidade da organização se não houver registros criptografados e não substitui backup da chave/catálogo nem um teste completo de recuperação operacional. Para restauração efetiva, com servidores parados, preservar banco e chave atuais, conferir a proveniência do backup, revogar sessões e revisar/cancelar notificações pendentes antes de reiniciar. Não misturar bancos ou chaves de organizações. Backups contêm dados privados e devem ficar em armazenamento protegido.

PostgreSQL continua pendente: a próxima arquitetura deve preservar chaves lógicas de tenant, relações de evidência, idempotência, isolamento de workers e agregados. Não há migração PostgreSQL, compactação automática, retenção de outros tipos de evidência, quota de disco obrigatória, ou homologação de escala nesta versão. O serviço permanece loopback.

O painel estima carga nominal de verificações agendadas e dias restantes até o limite bruto. Não é previsão de capacidade: desconsidera desligamentos, atrasos, verificações manuais e retenção futura. Com vários monitores, o limite pode ser atingido antes de existirem amostras elegíveis pela política mínima de 30 dias. Consulte [gate de transição PostgreSQL](docs/POSTGRESQL_TRANSITION.md); não aumente o limite indiscriminadamente.

## v0.18 — Portal do cliente e personalização institucional

- Com o servidor encerrado, preserve os backups do banco SQLite **e da chave `.key`** de cada organização. Atualize o código e inicie `python3 -B tenant_server.py`. As tabelas novas são criadas sem excluir medições ou contas existentes.
- Entre como ADMIN. Na seção **Clientes**, cadastre a empresa e vincule os monitores. No cabeçalho, abra **Portal do cliente**. Informe o nome comercial e uma cor institucional escura (contraste mínimo 4,5:1), e crie uma conta de cliente com senha inicial de pelo menos 12 caracteres. O PDF operacional e o PDF do portal usam a marca da organização. A marca padrão permanece DQR. Não há upload de imagem/logo nesta versão.
- A conta criada usa o login existente, com a organização correta. Ela possui escopo permanente de um cliente; não é um VIEWER interno. Sua sessão abre um portal somente leitura com indicadores de 24h, incidentes e exportação PDF. A API permite períodos de 1h, 24h, 7d e 30d no PDF. Sem acesso às APIs operacionais, capturas de tela, credenciais, notificações, auditoria ou dados de outro cliente.
- A vinculação de um monitor possui instante e marca de corte de IDs. Vínculos preexistentes começam na migração para v0.18. Reatribuir ou desvincular e vincular novamente cria uma nova fronteira: dados anteriores continuam na operação da agência, mas não no portal. Medições do mesmo segundo da vinculação são conservadoramente excluídas. Incidentes iniciados antes da fronteira não são compartilhados. Reatribuição durante uma renderização/probe em curso é bloqueada na API. Não há compartilhamento retroativo nesta versão.
- O administrador pode revogar uma conta e suas sessões; a revogação é definitiva nesta interface. A conta não pode ser promovida a usuário interno. Cliente arquivado não pode consultar dados. MFA e reset de senha por autosserviço, convites e gerenciamento de logotipos estão pendentes. Não compartilhe senhas em URLs/logs.
- As operações continuam locais. Não exponha o servidor HTTP, não publique o portal externamente e não use esta entrega como prova de segurança SaaS. SQLite DB-per-tenant, limites existentes e pendências dos workers continuam. A prévia estática não inclui contas reais nem acesso a portais. Para rollback, encerre o servidor e restaure código, banco e chave de um backup anterior à migração; **não execute versões antigas sobre bancos com contas de portal**, pois o backend antigo não conhece essa restrição de acesso.

## v0.19 — Commercial foundation (experimental)

Existing/new organizations start in `LOCAL` (free legacy mode: 20 active monitors, no monthly commercial quota; operational storage limit remains). No trial or paid contract is auto-activated. Catalog prices are **hypotheses** in BRL cents: `START_V1` R$299/month, 5 active monitors, 10,000 HTTPS attempts/calendar month UTC; `AGENCY_V1` R$599/month, 20 active monitors, 50,000 attempts/month. The 10,000 raw-record operational cap is separate and may stop checks earlier. Browser, accessibility and other features are not metered by this version. Retention never refunds quota. Counting starts on upgrade; historical checks are not billed retroactively. Each initiated HTTPS attempt consumes one unit even on crash or inconclusive outcome.

Admin-only **Comercial** shows contract, current usage, revisions, contracted MRR and annualized ARR. These are not revenue collected or accounting entries. No payment gateway, invoices, proration, renewals, or automatic charge. Only the trusted local Linux operator can change contracts, with the server stopped and exclusive catalog/database locks. Back up the data directory and key separately before changing contracts. Examples (adjust end date; exclusive midnight UTC):

```bash
python3 -B billing.py --org local
python3 -B billing.py --summary
python3 -B billing.py --org local --plan START_V1 --state TRIAL --ends 2026-12-20
# Only for a separately agreed contract; no financial action or collection:
python3 -B billing.py --org local --plan START_V1 --state ACTIVE --ends 2027-01-08
```

States: trial (once, max 14 days), active, past due, cancelled, expired (derived at expiration). Expired/past-due/cancelled contracts block new HTTPS checks and monitor activation; history stays accessible and monitors can be paused. Downgrade requires pausing excess active monitors; plan changes do not reset usage. No public deployment: shared process and SQLite remain experimental. For rollback stop the server and restore pre-upgrade data and key along with the prior commit; older code does not enforce the new commercial limits. A local operator can always modify files; this is not a tamper-proof financial ledger.

## v0.20 — Internationalization foundation (experimental)

- A preferência `pt-BR`, `en-US` ou `de-DE` fica no banco da organização; o padrão para instalações existentes é `pt-BR`. No cabeçalho do workspace, como ADMIN, selecione **Idioma da organização** e salve. A página será recarregada. As demais abas devem ser recarregadas para refletir a alteração.
- A alteração exige sessão, papel ADMIN e CSRF; contas restritas ao portal não podem alterar a configuração. Não há conversão automática de preços, alteração de contrato, mudança de fuso de cobrança ou de vigência. Os planos ainda são exclusivamente BRL; o frontend reconhece BRL/USD/EUR para futura expansão, não existem planos USD/EUR.
- Um catálogo central `locales.json` fornece os textos dos PDFs, portal do cliente, administração do portal, painel comercial, notificações humanas (e-mail/Telegram, idioma lido na tentativa de envio) e navegação/títulos/ações comuns do workspace. Nomes, hosts, evidências e códigos técnicos permanecem originais. O webhook JSON e sua assinatura não mudam.
- Relatórios preservam o UTC e apresentam formatação regional de datas/números; títulos, recomendações e metodologia usam o idioma persistido. A recomendação original do axe-core continua no idioma da ferramenta.
- **Limites:** a tela pré-login, mensagens de erro da API e detalhes/formulários operacionais ainda têm textos em português. A cobertura internacional do workspace é parcial, e não houve homologação linguística independente nem em Firefox real. A prévia offline continua em português. A arquitetura experimental continua local; nenhuma integração ou cobrança internacional foi habilitada.
- Backup: encerre o servidor e copie a pasta `data` inteira, incluindo chaves, antes de atualizar. A migração apenas cria `organization_locale` e preserva os dados. Para rollback de código, use o fluxo de revert do PR; a tabela adicional não modifica os contratos nem as tabelas existentes. Não apague chaves/bancos.

## v0.20.1 — Workspace Redesign

Visão geral orientada a monitores HTTPS reais, resultados recentes e incidentes confirmados. O laboratório permanece separado. Navegação agrupada com rolagem independente; configurações administrativas no cabeçalho; estilos compartilhados responsivos. Nenhuma alteração de banco, endpoints ou contratos. O indicador de últimos resultados 2xx usa somente monitores ativos com uma medição registrada, não representa SLA.

Validação: 129 testes Python e 16 contratos Node; prévia vazia renderizada em Chromium a 1366×768 e 390×844 e dashboard com respostas de API simuladas, sem rede externa. Homologação no Firefox do operador pendente.

## v0.21 — Infraestrutura de homologação

Veja [infra/README.md](infra/README.md): Docker Compose local (sem Browser Engine ou workers automáticos), systemd opcional, readiness, logs de ciclo de vida e backup/restauração de organizações em pasta independente. `python3 -B tenant_server.py` continua compatível; `--no-background-workers` desliga a execução automática. A publicação pública permanece bloqueada. PostgreSQL, proxy TLS seguro, isolamento de workers e auditoria de produção ainda são pendentes.

## v0.21.1 — Master Control Center

Painel administrativo global independente em [`master/`](master/README.md). Inicialize a identidade Master com MFA usando `python3 -B -m master.server --create-owner master` e inicie com `python3 -B -m master.server` (http://localhost:8097). Mantenha o workspace em http://127.0.0.1:8095. Consultas agregadas funcionam simultaneamente; a partir de v0.21.2, o cadastro e as alterações de contrato também podem ocorrer com ambos os servidores atualizados em execução. A operação pública permanece bloqueada. Consulte o README do Master para backup, restrições e rollback.


## v0.21.2 — Onboarding pelo Master

Cadastro com plano e contrato inicial (ativo ou trial), carregamento dinâmico de organizações e alteração contratual sem reiniciar o workspace. O modo local mantém o limite de três organizações. A primeira identidade Master continua provisionada uma única vez pelo terminal com MFA; não existe registro público. Backup e manutenção continuam offline. Leia [master/README.md](master/README.md) antes da atualização.
