# M3.4-B10 — timeout configurado, expiração não homologada

**Evolução M3.4-B11:** a proposta abaixo foi preparada como modo opt-in nativo,
sem conexão real. Ver [implementação, comando e aceite](ensaio-timeout-nativo.md).
As referências a modo ainda inexistente neste relatório registram o estado B10.

## Resultado e conclusão

Resultado conectado **informado pelo operador**, sem nova conexão nesta etapa:
`A/B1/B2/B3/B4/C/D OK`, `T FALHA`, `J/G/H/P OK`, 15 segundos configurados,
30,656 segundos decorridos, timeout ODBC não confirmado, encerramento OK.

O limite de 15 segundos **não foi comprovado** para WAITFOR no conjunto
SQL Anywhere 17.0.11.8360 / pyodbc 5.5.0 deste laboratório. O tempo é compatível
com os 30 segundos da espera, mas a saída B9 não diferencia retorno normal de
um erro diferente de HYT00 ocorrido ao final. Portanto, não prova sozinha que
a instrução concluiu normalmente, nem identifica um defeito específico do driver.
P OK confirma término/protocolo do filho, sem aprovar T. O supervisor não matou
o processo; nesse caso apareceria X FALHA. O catálogo completo permanece sem
homologação; **não definir IBD_LAB_QUERY_TIMEOUT_VERIFIED=yes**.

## Revisão estática do caminho nativo

| Ponto | Evidência e conclusão |
| --- | --- |
| `tests/lab_catalog.py:_load_timeout_api` | Carrega o Driver Manager de System32 por WinDLL, sem offsets privados. SQLHSTMT/SQLPOINTER são ponteiros; SQLINTEGER usa 32 bits; SQLRETURN usa 16 bits. |
| `tests/lab_catalog.py:_statement_timeout` | Usa o handle público `cursor.hstmt`, atributo 0 (SQL_ATTR_QUERY_TIMEOUT), inteiro 15 em ValuePtr, leitura em buffer SQLULEN (`c_size_t`) zerado. Aceita somente sucesso e releitura exata. |
| `tests/lab_timeout.py:diagnose_timeout` | Cria um cursor, configura seu atributo, consulta a identidade e executa WAITFOR no mesmo objeto. Não cria outro cursor no caminho T. |
| pyodbc 5.5.0 `cursor.cpp` | A execução sem parâmetros usa SQLExecDirectW/SQLExecDirect com `cur->hstmt`; o fechamento de resultados não equivale à destruição desse handle. A aplicação automática de QUERY_TIMEOUT aparece na criação do cursor, não como reset antes de cada execute. |
| Lacuna B9 | O código interrompia o fluxo ao reprovar T, portanto não relia o atributo em R nessa situação. A saída histórica não comprova o valor depois da espera. |

As assinaturas e o tratamento de inteiro em ValuePtr correspondem à
[especificação de SQLSetStmtAttr](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlsetstmtattr-function).
Ela também distingue fechamento de resultados (`SQLFreeStmt` com SQL_CLOSE)
de destruição de statement: o primeiro não redefine atributos. Ver também
[SQLGetStmtAttr](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlgetstmtattr-function)
e [fonte oficial do pyodbc 5.5.0](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/cursor.cpp).
Não foi encontrado defeito demonstrável nos tipos ctypes ou evidência de
configuração de um statement diferente. Isso não prova o comportamento interno
do driver. Testes mockados verificam o encadeamento, não o cancelamento real.

A [SAP documenta WAITFOR](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/818048c76ce210148727b1a40f9a5d29.html)
como suspensão com verificações periódicas de cancelamento. `CHECK EVERY 250`
controla essa verificação em milissegundos; não cria um temporizador de
SQL_ATTR_QUERY_TIMEOUT. A página não garante que esse atributo ODBC interrompa
WAITFOR. Não há evidência suficiente para afirmar que WAITFOR nunca seja
interrompível, que o driver ignore todos os timeouts ou que exista um bug
específico desta compilação.

Hipóteses ainda abertas: comportamento específico do driver para WAITFOR,
alteração do atributo durante a execução ou erro não identificado pela saída
histórica. A atualização diagnóstica abaixo separa essas possibilidades sem
consultar dados nem adicionar SET ao ensaio atual.

## Alternativas

| Mecanismo | Escopo e evidência | Limitação / decisão |
| --- | --- | --- |
| `connect(timeout=5)` | Abertura/autenticação, via atributo de login. | Não limita execução de consultas. Preservado. |
| `SQL_ATTR_QUERY_TIMEOUT=15` | Statement ODBC; set/get já observados com sucesso. HYT00 é o diagnóstico ODBC esperado. | Expiração no WAITFOR reprovada. Não usar como garantia homologada. |
| `SET TEMPORARY OPTION request_timeout = 15` | Servidor, requisições subsequentes da conexão atual. | Principal candidato, somente após autorização adicional. Sua eficácia no WAITFOR ainda precisa de ensaio. |
| `request_timeout` via OPTION de SELECT | Não consta na lista de opções permitidas nessa cláusula no manual SAP 17, p. 636. | Não propor sintaxe não documentada como alternativa somente SELECT. |
| `connection.timeout=15` | Setter de conexão do pyodbc, rejeitado no laboratório anterior. | Não recuperar esse caminho como fallback. |
| Supervisor de 45 segundos | Processo cliente inteiro; termina o filho se excedido. | Proteção externa, sempre reprovação se acionada. Não prova cancelamento da requisição no servidor. |
| Thread com cancelamento manual / consultas pesadas | Acrescentaria outro mecanismo ou carga sem comprovar o atributo original. | Não adotado. Não usar tabelas, loops ocupados ou carga contábil como gerador de atraso. |

## Candidato request_timeout: política, privilégios e transação

**Proposta para revisão; não implementada na CLI e não autorizada para execução
por esta etapa.** É um comando não SELECT que muda temporariamente o estado
da conexão, mesmo sem alterar tabelas. Exige aprovação específica da política
de comandos do laboratório. Não é fallback automático.

```sql
-- Somente proposta para uma etapa futura autorizada:
SET TEMPORARY OPTION request_timeout = 15;
-- Em requisição separada, na MESMA conexão:
SELECT CONNECTION_PROPERTY('request_timeout');
```

A seção [request_timeout, SAP 17, pp. 782–783](https://help.sap.com/doc/68c565f3ab4f480ea42a59fa2ebd444e/17.0/en-US/SQL-Anywhere-Server-Database-Administration-en.pdf#page=782)
admite inteiros de 0 a 86400 segundos; zero desativa o limite. A configuração
temporária para o próprio usuário não requer privilégio administrativo extra e
vale só na conexão atual. Isso não comprova privilégio mínimo da conta EXTERNO.
Alterações PUBLIC exigem SET ANY PUBLIC OPTION e estão fora do escopo.

O limite é aproximado e por requisição, em tempo de relógio. A configuração
deve ser uma requisição separada da espera: o servidor usa o valor existente no
início da requisição. Não colocar SET e WAITFOR num lote ou procedimento único.
Múltiplos fetches rápidos podem ultrapassar 15 segundos no total.

As [opções temporárias do usuário](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/8139bc2f6ce21014a3b19e21891f8725.html)
residem em memória e duram a conexão. Não tratar rollback como restauração da
opção; encerrar a conexão é obrigatório. Para o ensaio futuro, desabilitar
pooling antes da primeira conexão do processo filho, para evitar devolução da
sessão temporariamente configurada a um pool. Não mudar pooling global do painel.
Fechar o cursor da identidade antes de configurar a opção e abrir outro depois,
conforme a advertência SAP contra mudar opções enquanto um cursor está aberto
([Database Options](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/81352f726ce210149302d84e5936a5ca.html)).

A SAP identifica [SQLE_REQUEST_TIMEOUT](https://help.sap.com/docs/SAP_SQL_Anywhere/8534f27c56354283bd00fc8f77adaf94/80c445eb6ce21014adc0b9d88afa6400.html)
como SQLCODE **-1043**, SQLSTATE **57W01**. A interrupção descrita não implica
rollback da transação inteira; por isso rollback explícito continua obrigatório.
Comandos DML/DDL têm outros efeitos descritos nessa referência e não integram
o ensaio. Se houver bloqueio, outro erro de lock pode ser retornado; ele não
comprova expiração do WAITFOR.

57W01 deve ser distinguido de HYT00. A referência SAP lista ODBC 3 state como
`ERROR`; não garante que o primeiro argumento da exceção pyodbc será 57W01.
Se o driver apresentar HY000, **não** classificá-lo como timeout pelo texto da
mensagem. Uma etapa futura poderá precisar ler SQLSTATE/código nativo de
diagnósticos estruturados, antes de chamadas que substituam esses registros,
sem imprimir mensagens. Não analisar strings de erro com regex nem aceitar
HY000/HY008 como prova de timeout.

## Mudança diagnóstica aplicada nesta etapa

Somente `tests/lab_timeout.py`, seus testes e documentação foram ajustados.
Nenhum módulo operacional, SQL do catálogo, isolamento ou contrato JSON v1 mudou.

- Resultado categorizado da espera: retorno normal, HYT00, 57W01 reportado pelo
  servidor, cancelamento genérico, timeout de conexão, outro erro ou tempo
  incompatível. Mensagens, SQLSTATEs desconhecidos e valores de handles não saem.
- Releitura R ocorre também após conclusão sem timeout ou erro capturado em T.
- Confere a estabilidade do valor do handle antes/depois da espera. Os testes
  verificam que set/get e execute usam o mesmo handle e rejeitam sua troca.
- 57W01 não aprova o ensaio ODBC. A proposta de limite de servidor não pode ser
  homologada nesse modo, pois ele não configura request_timeout.
- Limite externo e falha do supervisor têm categorias próprias, sem usar stdout
  parcial ou stderr. Falhas de cursor/rollback/close continuam reprovando.
- Nenhum SET é executável pela CLI atual; nenhuma variável de homologação do
  catálogo é definida automaticamente.

## Plano mínimo futuro, sujeito a autorização específica

1. Aprovar exclusivamente `SET TEMPORARY OPTION request_timeout = 15`, sem
   qualificador de usuário/PUBLIC, e uma espera sintética na cópia descartável.
2. Preparar modo **separado**, sem alterar silenciosamente o modo ODBC. O
   supervisor continua com 45 segundos e as duas guardas de autorização atuais;
   acrescentar confirmação própria para a mudança de política.
3. Usar processo Windows novo, pooling desativado antes de conectar,
   `autocommit=False`, SharedMemory, ASTART=NO e timeout de login 5. Conferir
   servidor, banco e arquivo físico antes de qualquer SET. Nenhum dado pessoal.
4. Fechar cursor da identidade; configurar request_timeout e ler a propriedade
   na mesma conexão. Exigir valor numérico equivalente a 15 e falhar fechado em
   caso de rejeição, NULL, valor inesperado ou erro. Não consultar SYSOPTION para
   comprovar opção temporária: ela não aparece nessa visão.
5. Criar o statement de espera depois da opção. Para atribuir a interrupção ao
   servidor, configurar/reler SQL_ATTR_QUERY_TIMEOUT=0 **somente nesse statement
   sintético**, sob supervisor, sem mudar o modo ODBC ou as consultas do catálogo.
   Assim os dois mecanismos não competem pelo mesmo prazo de 15 segundos.
6. Executar uma única espera fixa de 30 segundos como requisição separada,
   medir com monotonic e capturar o diagnóstico antes de reler atributos.
7. Aprovar o mecanismo de servidor somente com evidência estruturada inequívoca
   de SQLE_REQUEST_TIMEOUT/57W01, tempo entre 14 e 25 segundos, propriedade ainda
   15, todos os recursos encerrados e supervisor sem intervenção. HYT00, retorno
   normal, erro genérico, prazo externo ou limpeza incompleta não aprovam esse modo.
8. Rollback e close sempre tentados independentemente; morte forçada significa
   encerramento não comprovado. Não repetir automaticamente. Uma aprovação
   dessa espera ainda não libera o catálogo completo ou a extração operacional.

Não foi preparado comando conectado com SET nesta etapa: o modo proposto
depende de revisão e autorização adicional, e ainda não existe na CLI.
Os comandos offline continuam sendo pytest e Ruff, sem flags de laboratório.

## Resultado offline desta etapa

No Windows, com o interpretador da `.venv`: **363 aprovados, 5 ignorados**.
O módulo de timeout tem 59 casos simulados, incluindo 14 novos. Ruff check,
Ruff format --check e git diff --check aprovados. Permanece o aviso já existente
de depreciação de Starlette/TestClient. Nenhuma conexão, espera real, SET ou
sincronização foi executada; não houve commit ou push.
