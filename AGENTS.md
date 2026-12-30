# AGENTS.md

Este repositório é a fonte canônica de regras operacionais do usuário.

Antes de executar trabalho técnico:
1. leia `README.md`;
2. identifique e leia as regras em `rules/` aplicáveis;
3. se houver regra do projeto em `projects/`, leia-a;
4. respeite a ordem de precedência definida no README;
5. para incrementos funcionais criados ou modificados, aplique `rules/e2e-validation.md`;
6. para TODOs operacionais, aplique `rules/todo-global.md`; quando o caminho assíncrono existir, publique o evento e não trate aceitação na fila como conclusão;
7. para terminal local/remoto, aplique `rules/terminal-execution.md`, `rules/command-gateway.md` e `rules/session-bootstrap.md`;
8. antes do primeiro comando local/remoto, execute `scripts/session_preflight.py` e exija `BOOTSTRAP_OK` com `state_validated=true`;
9. depois do bootstrap, todo comando deve passar pelo Command Gateway; Remote Desktop Commander é apenas transporte;
10. nunca usar PowerShell, CMD, Bash, WSL, SSH ou terminal irrestrito como fallback para contornar bootstrap/gateway;
11. para alteração de risco 2, use o worktree reservado/materializado para a sessão;
12. aplique `rules/progress-watchdog.md`: liveness não é progresso; heartbeat, lease e polling repetido não reiniciam o relógio; após o limite, reroteie ou bloqueie explicitamente.
13. valide evidências e controles contra falso positivo antes de declarar sucesso.
14. para recuperação/evolução de host com plano de controle já ativo, aplique `rules/control-plane-recovery.md`; use/extenda o plano de controle antes de qualquer launcher/GUI/manual, e trate bootstrap manual somente como migração única que instala auto-recovery permanente.

15. Antes de enviar qualquer entrega técnica executável, aplicar `rules/pre-delivery-validation.md`: testar previamente, corrigir e retestar, vincular evidência à versão atual e declarar explicitamente quando o teste real estiver indisponível.
16. Quando houver logs, falhas, incidentes ou cancelamentos recorrentes, aplicar `rules/log-driven-improvement.md`: sanitizar, deduplicar por fingerprint, separar causa-raiz/controle/cascata/ruído, aplicar Pareto somente a causas ativas, corrigir com prevenção e verificar reincidência.

17. Para todas as frentes, exija 100% dos gates obrigatórios aplicáveis com E2E real, readback, SHA e ambiente comprovados. `skipped`/`neutral` não são sucesso, e `não aplicável` precisa de justificativa. Validação completa não equivale a 100% de disponibilidade (`rules/e2e-validation.md`).

18. Para alterações por agentes destinadas a PR, aplicar `rules/agent-durable-pr-gate.md`: CAS persistido e relido, Validator independente, PR draft única e idempotência.
19. Antes de iniciar mudança destinada a PR, aplicar `rules/feature-pr-admission.md`: classificar `feature` ou `repair` com evidência externa, sem reclassificar reparo bloqueado como feature nem tratar pré-classificação como autorização de PR.

Exceção única para host novo sem Gateway instalado: usar `scripts/install_command_gateway_host.py` com SHA completo aprovado e hash próprio esperado; exigir `HOST_BOOTSTRAP_OK` e então passar imediatamente ao `session_preflight.py`. Não usar essa exceção como terminal genérico.

Se bootstrap, gateway, política, reserva ou validação falhar, interrompa a execução e reporte o bloqueio. Não contorne o controle.

Nunca registre segredos, tokens, credenciais ou dados confidenciais neste repositório.

## Continuidade e reutilização

- Comece pelo resultado e pela ação necessária. Priorize o produto ReqSys conforme `projects/reqsys.md`. Reaproveite a solução mais simples que preserve os controles.
- Em código reutilizável, concentre caminhos, campos, filtros, regras e parâmetros dos testes na seção inicial ou na configuração existente. Separe a lógica dos valores e mantenha segredos no cofre. Cubra sucesso, falha e regressão.
- Antes de escrever, confira autorização, custo adicional zero, versão e identidade estável. Reserve a chave de forma exclusiva no mecanismo existente. Após interrupção, reconcilie o destino antes de repetir e retome do último ponto confirmado. Teste concorrência, interrupção e repetição sem duplicidade.
- Aplique `rules/progress-watchdog.md` após 300 segundos sem avanço material. Registre o bloqueio uma vez com causa, impacto, responsável e próxima ação. Evite pacotes sucessivos sem avanço no destino.
- Separe implementação de operação. Exija releitura do efeito e validação independente na versão atual. Informe limites e pendências.
- Ao mudar uma regra, confira os pontos de acesso afetados. Atualize a fonte e referencie-a nas instruções e automações pertinentes. Mantenha no TODO Global o estado da demanda conforme `rules/todo-global.md`. Preserve autorizações específicas para integração, publicação, produção, exclusão, privilégio e gasto.
