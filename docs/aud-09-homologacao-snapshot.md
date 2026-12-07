# AUD-09 — Protocolo de homologação SNAPSHOT

Este protocolo descreve um ensaio futuro. A preparação e os testes offline
validam as guardas com simulações. O diagnóstico histórico registrou
`SnapshotIsolationState = OFF` na cópia então consultada. No laboratório
sintético separado `IBD_AUD09_LAB`, o resultado conectado informado para
o build 8360 foi `On`, com `extract_consistently()`, rollback e fechamento
aprovados. A consistência sob concorrência ainda precisa ser homologada.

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
conteúdo ordenado e relações entre registros. Contagens iguais sozinhas não
bastam para aprovar. Use barreiras explícitas entre sessões, com confirmação
de cada etapa e prazos, sem depender de esperas fixas.

| Cenário | Alterações e alcance da prova |
|---|---|
| A · Perfil mínimo | Quatro operações `UPDATE` entre V0 e V1 e uma atualização revertida da empresa. As quatro contagens ficam em `(1, 1, 1, 1)`. O executor implementa somente este cenário. |
| B · Especificação histórica | Quatro atualizações e inserção do ASO 2 levam V1 a `(1, 1, 1, 2)`. A reversão abrange o nome da empresa e a exclusão do ASO 2. Esse cenário exige outra cópia descartável e aprovação específica para `INSERT` e `DELETE` na tabela de ASOs. O executor atual não oferece um modo B. |

| Ordem | Sessão leitora | Sessão escritora e resultado esperado |
|---|---|---|
| 1 | Em conexão nova, confirme o destino e estado `ON` e encerre a pré-verificação. Desative autocommit, aplique SNAPSHOT via ODBC e confirme a propriedade. Leia V0 e sinalize que a visão está estabelecida. | Confirme a identidade da própria sessão conforme as pré-condições e aguarde a confirmação da primeira leitura antes de preparar V1. |
| 2 | Ainda na mesma transação, releia chaves, contagens e conteúdo. A leitura deve continuar integralmente em V0. | Prepare V1 em uma única transação e sinalize enquanto ela ainda está sem commit. |
| 3 | Após confirmação do commit, continue na mesma transação. Releia as entidades e as contagens de origem, intercalando a leitura inicial e a releitura de entidades relacionadas com o commit. Todas as leituras devem continuar integralmente em V0. Confirme a propriedade de isolamento ao terminar. | Faça commit de V1 somente após a leitura com a transação escritora ainda aberta. |
| 4 | Termine a visão com rollback. Em uma nova transação SNAPSHOT, confirme V1 integral, com o conteúdo e as chaves esperados para o cenário. | Mantenha V1 como referência confirmada. |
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

## Executor dedicado e preparação de V0

O [roteiro administrativo P1](aud-09-p1-provisionamento.md) é a referência
para o esquema, V0 e auditoria. Os scripts P1 estão vinculados ao destino
do P1. Preparar A exige variantes com guardas da nova identidade, revisadas
e autorizadas separadamente. A autorização do provisionamento não libera
o ensaio V0/V1.

`tests/aud09_concurrency.py` está vinculado, para desenvolvimento offline,
ao servidor `IBD_AUD09_A01`, banco `aud09_cenario_a01` e arquivo
`C:\Users\natan\AppData\Local\IBD-AUD09-Cenario-A\rodada-001\aud09_cenario_a01.db`.
O executor rejeita o banco P1 atual e o laboratório anterior. O UUID
da rodada aguarda definição no provisionamento autorizado.
Os roteiros de `IBD_M32_LAB` conservam sua guarda própria. Na etapa
administrativa, documente a criação da cópia exclusivamente a partir de um
banco novo, a identidade da instância e a vinculação do processo local ao
arquivo. Confirme que o volume é local e não redirecionado e que as ACLs
do arquivo e dos ancestrais impedem substituição por contas não autorizadas.
Registre proprietário, versão do servidor, build da DLL e configuração de
inicialização. Restrinja a instância às sessões do ensaio e a um observador
autorizado. Autorize separadamente o provisionamento, as escritas e a
observação das sessões no servidor.

Prepare somente as tabelas abaixo no esquema sintético `bethadba`, sem
triggers ou tabelas de negócio adicionais que alterem os resultados. As
chaves e FKs devem garantir as relações usadas pelos JOINs reais.

| Tabela | Colunas e tipos propostos | Linha V0 |
|---|---|---|
| `geempre` | `codi_emp INTEGER` (PK), `nome_emp VARCHAR(80)` | 909, `AUD09 V0` |
| `fofiliais` | `codi_emp, i_filiais INTEGER` (PK composta), `nome VARCHAR(80)`. FK para empresa | 909, 1, `AUD09 FILIAL` |
| `foempregados` | `codi_emp, i_empregados, i_filiais INTEGER`, `nome VARCHAR(80)`, `matricula VARCHAR(32)`, `admissao DATE`. PK por empresa e empregado. FK por empresa e filial | 909, 1, 1, `AUD09 V0`, `AUD09-1`, 2024-01-01 |
| `FOFERIAS_AQUISITIVOS` | `codi_emp, i_empregados, i_ferias_aquisitivos INTEGER` (PK composta), `data_inicio, data_fim, limite_para_gozo DATE`, `dias_direito, dias_gozados, dias_abono DECIMAL(6,2)`, `situacao VARCHAR(8)`. FK por empresa e empregado | 909, 1, 1, 2024-01-01, 2024-12-31, 2025-12-31, 30, 0, 0, `V0` |
| `FOEMPREGADOS_ATESTADOS_OCUPACIONAIS` | `codi_emp, i_empregados, i_atestado_ocupacional INTEGER` (PK composta), `data DATE`, `tipo VARCHAR(8)`, `data_vencimento DATE`. FK por empresa e empregado | 909, 1, 1, 2025-01-01, `V0`, 2026-01-01 |

- Separe das cinco tabelas do extrator a tabela de controle
  `bethadba.aud09_provisioning`, com `provisioning_id VARCHAR(36) NOT NULL`
  como chave primária e exatamente uma linha. O provisionador gera um UUID
  v4 em formato canônico minúsculo, registra-o no banco novo e guarda o
  valor esperado em registro administrativo independente. As duas contas
  podem apenas ler o marcador. O executor rejeita ausência, duplicidade
  ou divergência nas duas sessões antes de SNAPSHOT e DML. A identidade da
  instância, o caminho e o UUID são controles complementares.
- A conta `aud09_reader` precisa de `SELECT` nas cinco tabelas do extrator
  e na tabela de controle, além de acesso às propriedades de sua sessão.
  A situação funcional esperada continua `desconhecida`.
- A conta `aud09_writer` precisa de `UPDATE` somente em `nome_emp`,
  `nome` do empregado, `situacao` e `dias_gozados` de férias e `tipo`
  do ASO. Em A, use como referência `30-grants-minimo.sql`, com leitura
  somente das chaves dos predicados e do marcador para a escritora. A
  avaliação de privilégios efetivos, incluindo `PUBLIC`, continua
  obrigatória. Em B, `30-grants.sql` descreve o perfil integral histórico.
  Seus `INSERT` e `DELETE` incidem sobre a tabela inteira de ASOs.
- O executor exige `request_timeout=15` efetivo nas duas conexões, antes de
  qualquer DML. A preparação dessa condição é responsabilidade
  administrativa do laboratório. O executor não configura a opção.
  Confirme separadamente que os limites são efetivos nesse servidor e DLL.
- Em A, V0 e V1 têm uma linha por entidade e as mesmas chaves. V1 muda o
  conteúdo das quatro entidades. O rollback posterior desfaz a tentativa
  de gravar `AUD09 ABORTADA` na empresa. A leitura durante a escrita
  pendente e em nova visão após a reversão deve continuar em V1.

### Revisão administrativa antes de liberar as contas

No SQL Central, examine **Roles**, **System Privileges** e os privilégios
de objetos de cada conta, com **Show Inherited**. Examine também `PUBLIC`,
as funções alcançáveis e os privilégios por coluna. Como complemento em
uma futura sessão administrativa autorizada, `sp_displayroles` com
`expand_down` mostra a hierarquia aplicada a cada conta. A inspeção de
hierarquia deve ser acompanhada da inspeção das permissões de objetos.
[SAP — privilégios herdados](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/815471856ce210148cddef913f2d8a62.html)
· [SAP — sp_displayroles](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/8178df0c6ce210148dd6a3871e195f6d.html)
· [SAP — GRANT](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/8170c6fc6ce2101493ffcb6a7d1caba8.html)

| Verificação | Critério de aceite |
|---|---|
| Leitora | Sem DML nas tabelas, por concessão direta, herdada, propriedade ou rotina executável com direitos de definidor. |
| Escritora | Escrita somente nas colunas e operações listadas. Sem escrita na filial, no marcador ou fora das fixtures. Sem `UPDATE` nas chaves. |
| Ambas | Sem DDL, administração, delegação de privilégios, troca de identidade ou acesso a tabelas externas. Verifique se rotinas acessíveis via `PUBLIC` conferem direitos adicionais e examine a execução como invocador ou definidor. |

Registre o resultado por conta e objeto, vinculado ao UUID e à configuração
revisada. Alteração de permissões ou da base exige nova revisão.
`IBD_AUD09_PRIVILEGES_REVIEWED_ID` é a confirmação operacional desse
registro, que deve corresponder a `IBD_AUD09_PROVISIONING_ID`. O executor
não inspeciona o catálogo de privilégios, e as variáveis sozinhas não
comprovam as permissões. Qualquer divergência impede liberar a rodada.

### Condições para uma futura execução autorizada

A implementação offline não prepara a instância nem autoriza a escrita.
Antes de qualquer rodada conectada, exija aprovação específica de destino,
UUID, privilégios e DML. Obtenha o caminho e os identificadores do registro
administrativo independente. Em sessão dedicada, as credenciais das contas
sintéticas devem ser fornecidas por meio protegido e temporário, com
`SQLCONNECT` ausente. Mantenha as flags de execução desativadas até a
autorização da rodada.

O executor confirma identidade, marcador, conta efetiva e número distinto
das duas sessões. A escrita começa após a primeira consulta retornar
com metadados, conversão, limite de linhas e conteúdo esperado validados.
O commit só ocorre depois de confirmar V0 com a escrita ainda pendente.
O supervisor observa a relação pai-filho pelo Windows antes de entregar
o desafio. O desafio reduz o risco de invocação direta acidental e depende
também do controle de acesso ao host, ao código e às credenciais.

Preserve a saída sanitizada em JSON Lines em registro restrito. Ela traz
eventos ordenados, números de sessão, `COMMIT_INICIO`, `COMMIT_OK` e
confirmações de rollback e fechamento no cliente. O resumo diferencia
`ANTES_DA_ESCRITA`, `ESCRITA_SEM_COMMIT`, `CONFIRMADO` e `INCERTO`.
O resultado do processo e o estado do commit são independentes. Saída
incompleta pode deixar o commit incerto mesmo quando o início não foi
recebido. A falha após `COMMIT_OK` pode deixar V1 gravada.

Após qualquer resultado, o observador separado confirma a mesma instância
e banco e consulta `sa_conn_info`, com o privilégio `MONITOR` e a
permissão necessária para a rotina. Correlacione número de sessão, banco e
usuário e verifique `UncommitOps` enquanto houver sessão. Se faltar número,
correlacione as duas contas dedicadas e o intervalo do ensaio. Qualquer
sessão remanescente ou identidade inconclusiva impede aceite. Registre
somente a evidência necessária. Em resultado incerto, reconcilie V0/V1
com uma leitura autorizada e mantenha novas escritas bloqueadas até decisão
do operador. Prepare uma nova V0 somente sob outra autorização. Encerre a
sessão PowerShell dedicada ao terminar.
[SAP — sessões e transações pendentes](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/8151d59f6ce210149081f605f39b99c7.html)

## Limites, limpeza e evidências

- Separe 5 s configurados no login ODBC, 15 s por requisição no servidor,
  30 s por barreira concorrente e 120 s para o processo supervisionado,
  com até 5 s adicionais de espera após a tentativa de encerramento.
  O relógio monotônico do worker impede iniciar o commit após o prazo da
  barreira. O supervisor também mede a janela entre os eventos de início
  e fim, interrompendo o filho se a chamada permanecer bloqueada. A
  interrupção do filho não cancela nem confirma, por si só, o que ocorreu
  no servidor. Comprove login e cancelamento nativo em ensaios separados
  antes da rodada V0/V1.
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
- Na validação nativa, confira os `DATE` de admissão, férias e ASO, o
  retorno de `DECIMAL(6,2)` em férias e a normalização JSON. Em uma fixture
  separada, inclua valor fracionário e verifique que não foi truncado.
  Confirme as quatro contagens de origem, os `JOIN` pela empresa, filial
  e funcionário e o retorno `rowcount == 1` em cada atualização, incluindo
  a revertida. Os testes offline não comprovam esses resultados.

**GO** exige aprovação separada de destino, privilégios e escrita, identidade
confirmada nas duas sessões, aceite do extrator completo, limites efetivos
e limpeza confirmada.
**NO-GO** se faltar autorização ou evidência, se uma guarda falhar ou se
houver resultado divergente, timeout, limpeza incompleta ou pooling
inconclusivo. A aprovação deste ensaio isolado não libera o sender remoto,
o agendamento ou a execução em produção.
