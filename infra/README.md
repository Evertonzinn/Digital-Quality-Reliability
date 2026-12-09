# DQR 0.21 — infraestrutura de homologação (não produção)

Não exponha a aplicação à internet. Cookies locais não têm `Secure`; Host e Origin continuam restritos a localhost/127.0.0.1, na mesma porta. O servidor Python, SQLite e workers ainda não foram dimensionados para produção. Não configure Cloudflare Tunnel, DNS público, Caddy público ou firewall de entrada para a DQR. A migração PostgreSQL (v0.22), autorização, egress, TLS, proxy confiável, cookies seguros, revisão de segurança e testes de carga são gates antes de liberar o acesso. Um proxy público que reescreva Host/Origin para contornar estas restrições é expressamente inadequado.

## A. Notebook, modo nativo (continua compatível)

Dependências Debian 13: `sudo apt install python3-cryptography python3-reportlab`; Node é necessário somente para testes de interface. Não execute como root. O repositório deve estar em `~/projetos/Digital-Quality-Reliability` para o exemplo systemd.

```bash
bash infra/preflight.sh
python3 -B tenant_server.py
```

O modo acima preserva seu banco `data/` e inicia os workers como antes. Se quiser homologar sem agendamento e notificações automáticas, acrescente `--no-background-workers`. Isso NÃO bloqueia verificações manuais autorizadas. Não execute as duas instâncias na mesma porta ou sobre os mesmos arquivos. Os indicadores `/api/health` e `/api/ready` não exigem login e só retornam um estado genérico; readiness exige administrador ativo, acesso à tabela de medições e threads dos workers iniciados vivas. Não certifica disponibilidade de terceiros ou integridade completa.

## B. Homologação isolada com Docker Compose

Pré-requisitos: Docker Engine >= 28 (versões anteriores possuem ressalvas de publicação em loopback), plugin Compose v2 recente com suporte a `create_host_path: false`, Linux. O daemon Docker precisa estar operacional, e o operador precisa ter autorização para usá-lo. Não conceda esse acesso a usuários de clientes. A imagem não contém Chromium e não monta o socket Docker. A imagem base por tag e pacotes Debian não são builds reproduzíveis por digest; fixação e análise de supply chain ficam para o gate de produção. Rede bridge privada com saída para DNS/HTTPS conforme as verificações existentes; não é isolamento de egress completo. Não use rede host ou amplie a publicação. Não configure variáveis globais de notificações.

```bash
export DQR_UID="$(id -u)" DQR_GID="$(id -g)"
export DQR_STAGING_DATA="$HOME/.local/share/dqr-homolog-docker"
install -d -m 700 "$DQR_STAGING_DATA"
docker compose version
docker compose config --quiet
docker compose build
docker compose run --rm --no-deps dqr --create-user admin --role ADMIN
docker compose up -d
curl --fail http://127.0.0.1:8095/api/ready
docker compose logs --tail=50 dqr
```

Use usuário não root com UID/GID compatíveis com a imagem. Se houver conflito de UID/GID ou remapeamento rootless, interrompa e ajuste a propriedade com o operador; nunca abra permissões do banco/chave. Crie administrador somente uma vez. Não use a pasta `data/` original como volume. Encerre o servidor nativo antes de publicar a porta. A aplicação escuta `0.0.0.0` apenas *dentro* do contêiner, mediante opt-in explícito. O Compose publica apenas loopback; não há proxy externo. Workers de agendamento e notificação ficam desabilitados. O ambiente não monta o Browser Engine; ele deverá ser homologado separadamente. Limites iniciais: 1 CPU, 512 MiB, 128 PIDs, filesystem somente leitura exceto dados e tmpfs; logs limitados a 3 arquivos de 5 MB. Não são resultados de benchmark.

```bash
docker compose down # preserva dados no diretório externo
```

## C. Systemd opcional, serviço de usuário

Alternativa ao Docker, não execute simultaneamente. O serviço usa uma pasta de dados distinta e inicia sem workers. Crie o administrador antes de iniciar; não há senha padrão. Valide as opções de sandbox e cgroups na sua distribuição; algumas opções de isolamento em serviço de usuário dependem do suporte a namespaces/cgroups.

```bash
install -d -m 700 ~/.local/share/dqr-homolog ~/.config/systemd/user
python3 -B tenant_server.py --data-dir ~/.local/share/dqr-homolog --create-user admin --role ADMIN
install -m 644 infra/dqr-homolog.service ~/.config/systemd/user/dqr-homolog.service
systemctl --user daemon-reload
systemctl --user start dqr-homolog
systemctl --user status dqr-homolog
journalctl --user -u dqr-homolog -n 50
curl --fail http://127.0.0.1:8095/api/ready
```

Não habilite inicialização automática antes da homologação. Parada: `systemctl --user stop dqr-homolog`. O serviço não é instalador de produção.

## D. Backup e ensaio de recuperação offline

Encerre o servidor/serviço/contêiner e o Master antes de operar. O backup exige catálogo e bancos já inicializados. Não copia logs, caches, locks ou arquivos arbitrários. Valida SQLite, FKs e credenciais cifradas das organizações. A restauração cria uma pasta **nova**, revoga sessões copiadas e não inicia workers. A cópia contém as chaves de criptografia junto dos bancos: trate todo o backup como segredo, restrinja acesso (0700/0600), cifre a mídia antes de transportar e não envie ao GitHub. SHA-256 detecta alteração acidental, não é assinatura contra adulteração maliciosa. Se falhar, o diretório parcial é mantido e não deve ser adotado.

```bash
install -d -m 700 "$HOME/backups"
backup="$HOME/backups/dqr-$(date +%Y%m%d-%H%M%S)"
python3 -B infra_backup.py create data "$backup"
python3 -B infra_backup.py verify "$backup"
restore="$HOME/backups/restore-$(date +%Y%m%d-%H%M%S)"
python3 -B infra_backup.py restore "$backup" "$restore"
python3 -B tenant_server.py --data-dir "$restore" --no-background-workers --port 8096
```

Acesse `http://127.0.0.1:8096` para ensaio local. Não habilite workers em cópias: filas antigas podem conter notificações. Não confunda ensaio com promoção de backup, RTO/RPO medidos ou recuperação de perda do host. Para recuperar desastre, valide a cópia isolada e faça cutover manual com o servidor parado; reconcilie gravações e filas antes de reativar workers.

## E. Atualização e rollback controlados

1. Pare a instância; preserve cópia integral verificada do banco e chaves conforme D. Registre SHA anterior (`git rev-parse HEAD`).
2. `git pull --ff-only`; `bash infra/preflight.sh`. Em Docker, reconstruir imagem somente após backup e validação.
3. Inicie homologação com dados separados, confirme `/api/ready`, login, autorização por tenant, PDF e histórico. Valide CPU, memória e logs. Confirme porta publicada (`ss -ltn`).
4. Se falhar, pare a instância, mantenha a pasta alterada intacta. Prepare checkout do SHA anterior via `git worktree add --detach <novo-diretorio> <sha-anterior>` e restaure o backup em outra pasta. Não faça reset destrutivo ou downgrade sobre esquema alterado. Inicie o SHA anterior com dados restaurados em modo sem workers, se suportado, e reconcilie antes de reativar. Nunca sobrescreva a base em uso.

Caddy/Cloudflare ficam bloqueados até a revisão do perímetro. Se precisar acessar o laboratório por SSH, use um túnel autenticado e mantenha o browser apontando para `127.0.0.1:8095` (ex.: `ssh -L 8095:127.0.0.1:8095 usuario@servidor`), somente em ambiente autorizado. Não é publicação pública nem substitui TLS ou autenticação de produção.
