# Digital Quality & Reliability — laboratório 00

Prova de conceito local, descartável e independente. Não é um produto SaaS nem monitoramento de sites reais. Todos os dados são sintéticos. O servidor usa exclusivamente loopback, porta efêmera, e não recebe endereços externos.

## Execução

Python 3.10+:

```bash
python3 protocol_test.py
```

Sem dependências externas para essa suíte HTTP. Testa entrega correlacionada, descarte silencioso, identificador errado, rejeição, destino indisponível e duplicidade. Resultado observado: 6/6.

Opcional, em ambiente autorizado com Playwright Python e Chromium já instalados:

```bash
python3 lab.py --chromium /usr/bin/chromium
```

A execução de navegador no ambiente de criação foi bloqueada por política administrativa (ERR_BLOCKED_BY_ADMINISTRATOR). Nenhum cenário de navegador foi homologado; consulte browser_attempt.json. Não desative proteções para executar. O laboratório não utiliza CRM, e-mail, tags de publicidade, contas nem dados reais. Não foi validada entrega assíncrona; ausência no destino simulado significa apenas ausência observada naquele instante.

## Arquivos
- lab.py: serviço mock e tentativa de jornada Chromium.
- protocol_test.py: seis testes HTTP com biblioteca padrão.
- protocol_results.txt: saída dos testes executados.
- browser_attempt.json: evidência de bloqueio da tentativa no navegador.

## Próximo gate
Homologar em staging próprio e autorizado, com janela de espera e correlação no destino de teste, sem registrar conversão publicitária ou enviar notificações comerciais reais. Definir limites por tenant, autorização de domínio, proteção de rede, armazenamento de evidências e segregação de credenciais antes de aceitar clientes. Nenhum componente deve ser publicado como serviço de produção.
