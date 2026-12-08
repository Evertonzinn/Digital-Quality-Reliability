# Gate de migração PostgreSQL — v0.17

Status: desenho de transição, não implementação. A operação pública continua bloqueada.

## Sequência

1. Inventariar esquema e referências por organização a partir de uma cópia SQLite verificada. Identificar as tabelas `availability_*`, `https_*`, `browser_runs`, `notification_*`, `conversion_*`, carteira, jornadas, autenticação e `retention_daily`/`retention_policy`. Não misturar tabelas de organizações antes de estabelecer chaves de tenant.
2. Definir chaves compostas `(tenant_id, id)` para IDs locais e `(tenant_id, host)` para monitores. Todas as referências entre execução, transporte, incidentes, streaks, outbox, tentativas, navegador, evidência e carteira devem incluir o tenant. Referências opcionais continuam opcionais. Usar migrations versionadas; impedir consultas operacionais sem contexto autenticado. RLS com papel da aplicação sem BYPASSRLS pode ser defesa adicional, não substituto da autorização. Decidir se a identidade será central com memberships ou permanecerá separada na migração inicial.
3. Inventariar índices por tenant, host e timestamp, idempotência das notificações e regra de incidente ativo único. Migrar os timestamps para `timestamptz` preservando UTC, IDs locais sem colisão, evidências JSON com limites e agregados diários sem duplicar dados brutos. Não reconstruir P95 a partir de agregados.
4. Credenciais AES-GCM: não exportar em plaintext. Preservar vínculo de chave e AAD por organização, monitor, canal e revisão; se mudar o formato, recriptografar sob procedimento controlado com verificação e rollback. Senhas: verificar compatibilidade scrypt ou exigir reset controlado; invalidar sessões na transição. Não restaurar filas pendentes indiscriminadamente.
5. Agendamento e outbox: claims transacionais, leases, idempotência e quotas por tenant, orçamento global de CPU/RAM e armazenamento, worker sem acesso direto a credenciais do plano de controle. Validar que uma parada não cria rajadas de catch-up.
6. Ensaio: migração de cópia, contagem por tabela e tenant, integridade referencial, comparação de relatórios, incidentes, totais e rollups, testes adversariais de acesso cruzado e restauração. Medir throughput, latência, tamanho, duração de backup e RTO/RPO antes de alterar limites.
7. Cutover controlado com janela de manutenção: parar escritores/workers, backup final verificado e chave protegida, migrar e reconciliar, executar testes com envios externos bloqueados. Liberar gradualmente. Manter origem somente leitura; se rollback após novas gravações, reconciliar antes de retornar para não perder dados. Nenhuma destruição da origem até validação independente.

## Critérios de aceite

- Isolamento demonstrado em cada endpoint, worker, relatório e download de evidências, inclusive IDs iguais em tenants diferentes.
- Consistência de agregados e amostras, referências válidas, filas sem reenvios indevidos; recuperação testada com credenciais.
- Quotas e retenção aplicadas no backend; avaliação de carga real e política de backup/restore com metas definidas.
- Não habilitar portal de clientes ou billing público sobre o SQLite experimental sem revisão explícita dos riscos.
