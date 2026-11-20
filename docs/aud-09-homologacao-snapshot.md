# AUD-09 — Protocolo de homologação SNAPSHOT

Este protocolo descreve um ensaio futuro. A preparação e os testes offline
validam as guardas com simulações. O último diagnóstico registrado indicou
`SnapshotIsolationState = OFF` na cópia então consultada. A disponibilidade
atual e a consistência sob concorrência continuam pendentes.

## Pré-condições e autorização

- Obtenha autorização separada para o ensaio conectado e para a preparação e
  escrita de fixtures. Use uma cópia descartável de SQL Anywhere 17 com dados
  exclusivamente sintéticos. Preserve produção, cópias com dados reais e o
  laboratório Host-Only congelado.
- Registre a versão do servidor, a DLL ODBC homologada e o destino físico
  revisado fora do repositório. Antes de conectar, confira o perfil local
  SharedMemory, `ASTART=NO`, autorização explícita e arquivo esperado. Na
  sessão efetiva, confira servidor, banco e arquivo. Os roteiros atuais
  aceitam somente o destino de laboratório já cadastrado. Um novo destino
  sintético exige revisão e autorização próprias antes de testar.
- Use uma conta leitora com acesso de leitura às tabelas sintéticas e às
  propriedades necessárias. Use uma conta escritora distinta, com DML somente
  nas fixtures autorizadas. Reserve provisionamento, DDL e observação de
  sessões a papéis autorizados pelo responsável do banco. Registre como a
  separação foi verificada sem guardar credenciais.
- Antes de qualquer DML, confira na própria sessão escritora a identidade
  efetiva do servidor, o nome do banco e o caminho físico do arquivo.
  Os três valores devem corresponder exatamente à cópia descartável
  autorizada e à identidade efetiva confirmada na sessão leitora. A
  autorização ou identificação da leitora não substitui essa conferência.
  Diante de divergência, resposta ausente ou erro na verificação, interrompa
  ambas as sessões sem executar DML. Repita a conferência se a conexão
  escritora for substituída.
- Na conexão leitora, verifique a identidade e leia
  `DB_PROPERTY('SnapshotIsolationState')`. Prossiga somente com `ON` e depois
  de encerrar a leitura preliminar com rollback. `OFF`, transição, resposta
  indeterminada ou erro de limpeza interrompem o ensaio. Os roteiros
  preservam a configuração do servidor e recusam fallback.

## Ensaio concorrente planejado

Prepare duas versões canônicas de fixtures relacionadas, V0 e V1. Use
identificadores sintéticos determinísticos e registre contagens, chaves,
conteúdo ordenado e relações entre registros. V1 deve incluir atualização
com contagem constante e inserção ou exclusão. Assim, contagens iguais
sozinhas não bastam para aprovar. Use barreiras explícitas entre sessões,
com confirmação de cada etapa e prazos, sem depender de esperas fixas.

| Ordem | Sessão leitora | Sessão escritora e resultado esperado |
|---|---|---|
| 1 | Em conexão nova, confirme o destino e estado `ON` e encerre a pré-verificação. Desative autocommit, aplique SNAPSHOT via ODBC e confirme a propriedade. Leia V0 e sinalize que a visão está estabelecida. | Confirme a identidade da própria sessão conforme as pré-condições e aguarde a confirmação da primeira leitura antes de preparar V1. |
| 2 | Ainda na mesma transação, releia chaves, contagens e conteúdo. A leitura deve continuar integralmente em V0. | Prepare V1 em uma única transação e sinalize enquanto ela ainda está sem commit. |
| 3 | Após confirmação do commit, continue na mesma transação. Releia as entidades e as contagens de origem, intercalando a leitura inicial e a releitura de entidades relacionadas com o commit. Todas as leituras devem continuar integralmente em V0. Confirme a propriedade de isolamento ao terminar. | Faça commit de V1 somente após a leitura com a transação escritora ainda aberta. |
| 4 | Termine a visão com rollback. Em uma nova transação SNAPSHOT, confirme V1 integral, com as atualizações e as chaves adicionadas ou removidas esperadas. | Mantenha V1 como referência confirmada. |
| 5 | Leia novamente durante e após o ensaio de rollback da escritora. Nenhuma alteração revertida deve aparecer, inclusive em uma nova visão. | Prepare alterações identificáveis e faça rollback, sem confirmar. |

O aceite exige igualdade de chaves, conteúdo e contagens com a versão
esperada em cada etapa. Reprove leitura suja, resultado misto, mudança
parcial entre entidades, registro fantasma na visão antiga, ausência de V1
na visão nova ou isolamento diferente de SNAPSHOT. Um `SELECT 1` bem-sucedido
somente comprova a etapa de controle daquele roteiro.

## Aceite do extrator completo

Além das verificações de sessão, execute em uma futura rodada supervisionada
o fluxo real de `extract_consistently()` chamando `extract_snapshot()`, com
dados exclusivamente sintéticos na cópia descartável autorizada. Retenha
o resultado em memória, sem chamar o sender ou publicar snapshots.

Use uma barreira de observação entre consultas reais da leitora. Quando a
primeira consulta de dados concluir, suspenda o avanço para a próxima,
sinalize a escritora e aguarde a confirmação do commit de V1. Só então
libere as demais consultas do extrator na mesma sessão. Registre a ordem
dos eventos para demonstrar que o commit ocorreu depois da consulta
concluída e antes da próxima. Sem essa evidência, a rodada é inconclusiva.

Compare o conteúdo completo ordenado por chave, as contagens de origem e
as relações entre empresas, funcionários, férias e ASOs. A extração em
andamento deve corresponder integralmente a V0. Após encerrar a visão
leitora, repita o fluxo real em nova transação e exija correspondência
integral com V1. Use as chaves do contrato do snapshot, inclusive as
compostas, e compare os campos das quatro entidades. Exclua da comparação
de conteúdo os metadados gerados por execução, como UUID do snapshot e
horário de geração. A resposta de `SELECT 1` e a propriedade de isolamento,
sozinhas, não atendem a esse aceite.

## Limites, limpeza e evidências

- Defina limites com o responsável antes do ensaio. Como ponto de partida
  para a revisão, proponha 5 s para conexão, 15 s por requisição ou espera
  de barreira e 120 s totais. Os valores só valem após comprovar que o
  driver e o supervisor realmente os aplicam. Timeout, bloqueio, divergência
  ou sessão não observável suspendem o ensaio. Preserve a evidência de
  falha e acione o responsável para conferir a limpeza.
- Registre rollback da leitora e commit ou rollback da escritora, além do
  fechamento de cursores e conexões. Uma observação autorizada no servidor
  deve confirmar que as transações terminaram e que as sessões de teste
  não ficaram ativas indevidamente. Fechamento da aplicação sozinho não
  comprova encerramento da sessão física.
- Faça a primeira rodada com pooling desabilitado antes da primeira
  conexão, em processo dedicado. Se o perfil pretendido usar pooling,
  repita a verificação separadamente e confirme que uma conexão reutilizada
  não herda transação, visão, isolamento inesperado ou estado residual.
  Término forçado do processo reprova o ensaio e exige observação posterior.
- Retenha o commit testado, versões e identidade física em registro
  restrito. Registre códigos de etapa, tempos, estados de isolamento,
  contagens, resumos do conteúdo sintético e resultado da limpeza. Exclua
  senhas, strings ODBC, diagnósticos brutos e dados reais do relatório.

**GO** exige aprovação separada de destino, privilégios e escrita, identidade
confirmada nas duas sessões, aceite do extrator completo, limites efetivos
e limpeza confirmada.
**NO-GO** se faltar autorização ou evidência, se uma guarda falhar ou se
houver resultado divergente, timeout, limpeza incompleta ou pooling
inconclusivo. A aprovação deste ensaio isolado não libera o sender remoto,
o agendamento ou a execução em produção.
