# DQR Master v0.21.1 — controle local

Pasta e processo independentes. Não há exposição pública. Use o workspace em `http://127.0.0.1:8095` e o Master em `http://localhost:8097` (Host e Origin exatos). Cookies não têm Secure neste laboratório HTTP. Não use proxy público. A identidade Master não existe nos bancos dos clientes: `master/data/master.sqlite3` e sua chave `.key` são separados. Uma conta proprietária, MFA obrigatório, uma sessão ativa, expiração após 15 minutos ociosos ou quatro horas. A mesma identidade não serve para o workspace. Não execute como root.

## Primeiro acesso (na raiz do repositório)

```bash
python3 -B -m master.server --create-owner master
python3 -B -m master.server
```

Use um autenticador TOTP (SHA1, 6 dígitos, 30 s); cadastre manualmente a chave exibida no terminal e confirme o código. Não compartilhe a chave nem o código. Aguarde o próximo código para login. O workspace deve ter sido inicializado anteriormente para o catálogo existir. Dependência existente: `python3-cryptography`. Não há senha padrão. Não há reset pela web ou recuperação automatizada do MFA.

Abra `http://localhost:8097`. O workspace pode rodar em outro terminal durante consultas. O painel oferece dados agregados por organização, MRR contratado, ARR anualizado, consumo, incidentes e auditoria. Dados indisponíveis aparecem como leitura parcial; não são considerados zero. Os totais são amostras de bancos independentes, não um snapshot global atômico. Não há telemetria dos workers, financeiro realizado, churn ou gateway.

## Alterações administrativas

Pare o workspace e quaisquer serviços de manutenção antes de criar organização ou editar contrato. O backend usa os locks existentes e recusa alterações com os bancos ativos; mantenha o Master aberto. Selecione a organização, confira plano/estado/vencimento e confirme com **um novo código MFA**. Reinicie o workspace para carregar o catálogo atualizado. O limite experimental de três organizações permanece; a nova conta da agência é criada no modo LOCAL sem MFA inicial. Não há exclusão de organização. Contratos reutilizam as regras atuais de revisão, trial e downgrade; não efetuam cobranças. Auditoria registra intenção e resultado, nunca senha/código. Se INTENT não tiver resultado, confira o catálogo/contrato antes de repetir; a auditoria e a transação de negócio estão em bancos diferentes.

## Backup e rollback

Pare ambos os servidores. Use o backup existente para `data/` e preserve separadamente `master/data/` (permissões 0700/0600, mídia cifrada, inclua chave). O backup de infraestrutura existente não cobre o Master. Não envie esses arquivos ao GitHub. Para rollback de código, mantenha os bancos e a chave Master preservados offline; restaure cópia anterior do workspace somente se necessário e após reconciliar alterações comerciais. Não restaure sessões Master em uso: na cópia restaurada, com o processo parado, elimine as linhas de `master_sessions` antes de iniciar. Não reutilize código MFA já consumido. Nenhuma alteração no esquema dos bancos existentes para instalar o Master.

A separação é de aplicação, processo, sessão e identidade; o usuário Linux continua compartilhado, portanto não é isolamento de infraestrutura de produção. Não há suporte a Docker para o Master nesta etapa. PostgreSQL, gestão de equipe, recuperação MFA, gateway, suporte e hardening permanecem pendentes.
