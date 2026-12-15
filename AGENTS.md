# Integração BD Domínio — instruções permanentes

## Prioridade
Entregar o MVP mínimo (login, painel, férias, ASOs e dois PDFs), sem refatorações ou funcionalidades opcionais. Segurança, integridade, manutenibilidade e escalabilidade proporcionais ao escopo.

## Contexto e evidências
Consultar primeiro `docs/projeto/ESTADO-ATUAL.md`, se existir, e em seguida apenas os módulos e testes pertinentes. Distinguir fatos comprovados na cópia local, laboratório sintético e produção. Não reconstruir análises já documentadas.

## Autorizações
Análise não autoriza execução; uma tarefa autorizada não autoriza a próxima. Sem acesso a produção, conexão real, credenciais, rede, Docker ou deploy sem aprovação específica. Não alterar configurações, dados, nem desbloquear política remota sem autorização. Nunca imprimir segredos ou dados pessoais.

## Git e qualidade
Verificar mudanças preexistentes antes de editar. Preservar A1, A2, diffs e arquivos não rastreados. Sem commit, push, reset, checkout ou limpeza sem aprovação específica. Executar testes apenas quando autorizados; preferir testes direcionados e revisão proporcional ao risco.

## Terminologia
A3 de proveniência dos dados não é a sequência histórica A3.4-E1 do laboratório sender.

## Entrega
Relatar brevemente mudanças, evidências, limites, riscos e próxima ação não executada. Atualizar o estado documental apenas quando autorizado.

## Continuidade por requisitos
- Em novas tarefas, ler primeiro `docs/projeto/ESTADO-ATUAL.md`; seguir a referência ao incremento ativo em `docs/projeto/incrementos/`.
- Requisitos, tarefas, estado, validação e impedimentos de cada incremento ficam no documento do próprio incremento. Não duplicar especificações em relatórios gerais.
- Decisões técnicas estão em `docs/projeto/DECISOES.md`. Itens Propostos ou Bloqueados não autorizam implementação das decisões em aberto.
- Executar tarefas explicitamente aprovadas e seguras de forma autônoma, inclusive testes locais; interromper somente a decisão que exigir responsável conforme a política do projeto.
- Registrar evidências somente após executá-las; distinguir cópia local, laboratório sintético e produção.
- Nunca avançar para outro incremento, Docker, servidor, banco ou dados reais sem autorização específica.

## Continuidade diante de bloqueios
- Registrar o bloqueio, sua causa e as condições para resolvê-lo; identificar tarefas independentes já especificadas e autorizadas e continuá-las dentro do escopo vigente.
- Se não houver tarefa executável autorizada, preparar proposta para o próximo incremento, sem executá-lo automaticamente. Comparar alternativas com vantagens, riscos e impactos e recomendar a mais adequada ao IBD.
- Consultar o responsável quando uma decisão ou autorização for necessária. Bloqueio não autoriza ampliar escopo nem acessar ambientes protegidos.
