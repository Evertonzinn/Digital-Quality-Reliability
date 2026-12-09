# DQR Master v0.21.2 — controle local

Pasta e processo independentes. Não há exposição pública. Use o workspace em `http://127.0.0.1:8095` e o Master em `http://localhost:8097` (Host e Origin exatos). Cookies não têm Secure neste laboratório HTTP. Não use proxy público. A identidade Master não existe nos bancos dos clientes: `master/data/master.sqlite3` e sua chave `.key` são separados. Uma conta proprietária, MFA obrigatório, uma sessão ativa, expiração após 15 minutos ociosos ou quatro horas. A mesma identidade não serve para o workspace. Não execute como root.

## Primeiro acesso (na raiz do repositório)

```bash
python3 -B -m master.server --create-owner master
python3 -B -m master.server
```

Use um autenticador TOTP (SHA1, 6 dígitos, 30 s); cadastre manualmente a chave exibida no terminal e confirme o código. Não compartilhe a chave nem o código. Aguarde o próximo código para login. O workspace deve ter sido inicializado anteriormente para o catálogo existir. Dependência existente: `python3-cryptography`. Não há senha padrão. Não há reset pela web ou recuperação automatizada do MFA.

Abra `http://localhost:8097`. O workspace pode rodar em outro terminal durante consultas. O painel oferece dados agregados por organização, MRR contratado, ARR anualizado, consumo, incidentes e auditoria. Dados indisponíveis aparecem como leitura parcial; não são considerados zero. Os totais são amostras de bancos independentes, não um snapshot global atômico. Não há telemetria dos workers, financeiro realizado, churn ou gateway.

## Alterações administrativas

Com os dois servidores atualizados e em execução, abra **Organizações e contratos → Nova organização**. Informe identificador, nome, administrador inicial, senha, plano, situação inicial (ativo ou trial) e vencimento UTC. Confirme com **um novo código MFA**. O contrato é gravado antes de publicar a organização no catálogo; a conta entra vazia. O workspace consulta o catálogo a cada dois segundos, inicializa o novo contexto e seus workers (exceto no modo `--no-background-workers`), sem reiniciar os demais. Aguarde o carregamento antes do primeiro login. Readiness fica indisponível enquanto o catálogo registrado não estiver completamente carregado. Se houver falha de carga, confira os logs locais; não recrie o cadastro.

Use **Editar contrato** para ativar, renovar, alterar plano ou marcar inadimplente/cancelado. As mudanças são transacionais, com revisão otimista e MFA. A suspensão comercial impede novas tentativas HTTPS e novas ativações de monitor; tentativas já reservadas podem terminar. Não bloqueia login, consulta ao histórico, Browser ou envio de notificações previamente enfileiradas. Não há cobrança real. O limite experimental de três organizações (incluindo `local`) permanece. Não há exclusão, alteração de slug ou descarregamento dinâmico de organizações. A conta inicial da agência não tem MFA; configure-a posteriormente conforme a política de segurança antes da produção.

O processo do workspace usa um lock exclusivo próprio e locks compartilhados de catálogo/bancos; os comandos de backup, retenção e manutenção offline continuam exigindo locks exclusivos e não podem correr simultaneamente. Os contratos usam `BEGIN IMMEDIATE` e verificação de revisão. Versões anteriores não suportam esse protocolo; atualize ambos os servidores juntos. A auditoria registra intenção e resultado, nunca senha/código. Se INTENT não tiver resultado, confira o catálogo/contrato antes de repetir. Uma falha de provisionamento pode deixar arquivos não registrados para revisão offline; não serão adotados automaticamente.

## Backup e rollback

Pare ambos os servidores. Use o backup existente para `data/` e preserve separadamente `master/data/` (permissões 0700/0600, mídia cifrada, inclua chave). O backup de infraestrutura existente não cobre o Master. Não envie esses arquivos ao GitHub. Para rollback de código, mantenha os bancos e a chave Master preservados offline; restaure cópia anterior do workspace somente se necessário e após reconciliar alterações comerciais. Não restaure sessões Master em uso: na cópia restaurada, com o processo parado, elimine as linhas de `master_sessions` antes de iniciar. Não reutilize código MFA já consumido. Nenhuma alteração no esquema dos bancos existentes para instalar o Master.

A separação é de aplicação, processo, sessão e identidade; o usuário Linux continua compartilhado, portanto não é isolamento de infraestrutura de produção. Não há suporte a Docker para o Master nesta etapa. PostgreSQL, gestão de equipe, recuperação MFA, gateway, suporte e hardening permanecem pendentes.
