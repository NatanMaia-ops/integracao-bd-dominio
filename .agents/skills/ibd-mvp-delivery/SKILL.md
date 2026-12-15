---
name: ibd-mvp-delivery
description: Desenvolver, testar e revisar mudanças locais do MVP Integração BD Domínio, usando o contexto existente sem repetir auditorias, com preservação de Git, contratos JSON/SQLite, A1/A2 e segurança.
---

# Execução enxuta do MVP

1. Ler `AGENTS.md` e o estado do projeto, se existentes; depois, somente arquivos ligados à tarefa.
2. Delimitar objetivo, autorização e bloqueador P0/P1 resolvido. Não implementar P2 sem pedido específico.
3. Antes de editar, inspecionar `git status --short` e os diffs pertinentes. Não sobrescrever trabalho existente.
4. Aplicar a menor alteração sustentável, preservando JSON v1, esquema SQLite, elegibilidade A1, filtros A2, autenticação e PDFs.
5. Executar apenas verificações autorizadas e proporcionais ao risco; não inferir que testes antigos rodaram nesta sessão.
6. Entregar resumo conciso: alterações, evidências de testes, risco residual e próximo passo **não executado**.
7. Atualizar estado documental somente quando houver permissão explícita para editar documentos.

## Critérios
- Nunca mapear situação funcional desconhecida para `ativo` por conveniência.
- Sem acesso a produção, credenciais, rede, Docker, DB real, sender, SFTP ou deploy sem autorização separada.
- Evitar abstrações especulativas, cache e reread integral de snapshots sem evidências de necessidade.
- Não executar commit/push/reset/checkout automaticamente.
