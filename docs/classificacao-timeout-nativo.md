# M3.4-B16 — classificação e evidência do timeout nativo

**Documento histórico da B16.** O resultado estruturado conectado informado
posteriormente e a política de aceite da B18 estão em
[revisão do aceite](revisao-aceite-timeout-nativo.md). Os critérios estritos
57W01/-1043 descritos abaixo eram os critérios vigentes na B16. O resultado
conectado aprovado na B19 consta na revisão do aceite.

## Resultado e limites do diagnóstico

O operador informou 15 segundos configurados, espera sintética nominal de
30 segundos, duração de 15,047 segundos, T FALHA com
`diagnostico_nao_confirmado` e R/J/G/H/P OK. Nenhum novo ensaio conectado foi
executado nesta etapa.

**Na implementação revisada**, esse resultado corresponde a SQL_ERROR (-1) de
SQLExecDirectW, seguido de uma coleta que não confirmou a cadeia exigida. O
retorno normal teria outra categoria. A duração é compatível com interrupção
por request_timeout, mas não comprova a causa. P OK exclui intervenção do
watchdog nesse fluxo; não converte T FALHA em aprovação.

O defeito diagnóstico confirmado era a perda de informação: diferentes causas
de rejeição eram condensadas no mesmo resultado, sem preservar os campos
estruturados para análise. Não foi identificado um valor real de SQLSTATE ou
código nativo neste banco, nem um defeito comprovado do driver.

| Hipótese | Como produziria a rejeição atual | Evidência futura necessária |
| --- | --- | --- |
| SQLSTATE ODBC alternativo com código -1043 | HY000/-1043, por exemplo, não satisfaz 57W01/-1043. | Campos estruturados e origem SQLGetDiagRecW; sem conversão automática. |
| SQLSTATE correto, código diferente/zero | Um dos dois campos diverge. | Código efetivamente devolvido no NativeErrorPtr. |
| Cadeia mista | Um registro confirma o par, mas outro contém erro/aviso diferente. | Registros individualizados, sem ignorar os demais. |
| Falha da coleta | API não aceita a chamada, retorna erro/handle inválido, dados inválidos ou nenhum registro. | Categoria da coleta, sem usar mensagens ou buffers de exceção. |
| Cadeia acima do limite | Há mais de oito registros. | Categoria limite_excedido; continuar reprovado. |
| Outro erro próximo de 15 segundos | Coincidência de tempo não determina o mecanismo. | Diagnóstico completo; duração nunca basta. |

## O que o pyodbc 5.5.0 realmente expõe

A revisão usou a [fonte oficial errors.cpp da versão 5.5.0](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/errors.cpp).
GetErrorFromHandle/GetError coloca o SQLSTATE inicial em args[0] e a mensagem
composta em args[1]. O código nativo é formatado no texto, sem inteiro separado
garantido. No Windows, registros adicionais são concatenados; seus prefixos
reutilizam o SQLSTATE inicial. Isso não forma uma lista de registros estruturados.
Outros caminhos internos, como RaiseErrorV, podem ordenar args de outro modo.

Assim, não extraímos números por regex, não usamos args[2] como código nativo,
não pesquisamos 57W01 dentro de mensagens e não tratamos um inteiro incluído
manualmente em uma exceção simulada como garantia da API. Um resumo seguro de
exceção pode informar o SQLSTATE inicial com formato válido, mas mantém o
código nativo como indisponível e nunca aprova o ensaio nativo.

**O caminho nativo já não depende de uma exceção pyodbc para o WAITFOR:** usa
SQLExecDirectW no handle público e imediatamente SQLGetDiagRecW. Portanto,
alterar parsing de args não corrigiria esse resultado. O resumo de exceções
é usado no modo ODBC para explicar a diferença entre as duas origens.

## Contrato dos diagnósticos ODBC

[SQLGetDiagRec](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlgetdiagrec-function?view=sql-server-ver15)
fornece separadamente SQLSTATE, NativeErrorPtr e MessageText para cada registro.
O código usa os dois primeiros; MessageText permanece NULL. O suporte a essa
chamada sem texto é documentado, mas a compatibilidade efetiva do driver não é
presumida se a API retornar falha. Não foi adotado fallback que leia mensagens.

O [ciclo de diagnósticos ODBC](https://learn.microsoft.com/en-us/sql/odbc/reference/develop-app/using-sqlgetdiagrec-and-sqlgetdiagfield)
exige leitura antes de outra operação substituir os diagnósticos do handle.
A captura continua anterior a SQLGetStmtAttr, releitura da opção, rollback e
close. Cada registro conserva seu próprio SQLSTATE/código. SQL_SUCCESS e
SQL_SUCCESS_WITH_INFO da leitura são aceitos; SQL_NO_DATA encerra a cadeia.

A [referência SAP 17 de SQLE_REQUEST_TIMEOUT](https://help.sap.com/docs/SAP_SQL_Anywhere/8534f27c56354283bd00fc8f77adaf94/80c445eb6ce21014adc0b9d88afa6400.html)
identifica SQLSTATE 57W01 e SQLCODE -1043, mas lista o estado ODBC como ERROR.
Isso não comprova quais campos o driver deste laboratório devolveu. O SQLSTATE
descrito pelo servidor, um SQLSTATE contido em mensagem e o SQLSTATE estruturado
de ODBC são evidências diferentes. Nenhum mapeamento alternativo foi aprovado.

## Instrumentação aplicada

O resultado interno recebe um relatório por execução, sem estado global:
origem, categoria e até oito registros com somente SQLSTATE e código nativo.
A origem distingue SQLGetDiagRecW, SQLExecDirectW e pyodbc.Error.args.

Na saída adicional aparecem apenas esses campos, além das etapas e do tempo
já existentes. Exemplo **sintético**, que não descreve dados coletados agora:

```text
tempo_decorrido_s=15.047
resultado_consulta=diagnostico_nao_confirmado
diagnostico_origem=SQLGetDiagRecW
diagnostico_categoria=sqlstate_divergente
diagnostico_1_sqlstate=HY000
diagnostico_1_codigo_nativo=-1043
timeout_nativo_confirmado=NAO
```

| Categoria adicional | Interpretação |
| --- | --- |
| par_nativo_confirmado | Cadeia completa contendo somente o par esperado; ainda exige janela e todas as demais etapas. |
| sqlstate_divergente | Código -1043 em cadeia homogênea com outro SQLSTATE. |
| codigo_nativo_divergente | SQLSTATE 57W01 em cadeia homogênea com outro código. |
| diagnosticos_mistos | Registros distintos; não aprovar porque apenas um combina. |
| sem_registros | Nenhum registro de diagnóstico disponível. |
| falha_api | Leitura rejeitada/inesperada ou exceção na chamada, sem detalhes brutos. |
| limite_excedido | Mais de oito registros; os primeiros não comprovam a cadeia inteira. |
| campos_invalidos | SQLSTATE fora do formato; o valor inválido é suprimido. |
| excecao_sem_codigo_nativo | Origem pyodbc.Error.args, sem inteiro nativo estruturado. |
| formato_excecao_invalido | Não há SQLSTATE inicial utilizável; não procurar no texto. |

O supervisor valida novamente o relatório antes de imprimir: chaves exatas,
origens/categorias enumeradas, SQLSTATE com cinco caracteres ASCII maiúsculos
ou dígitos, código inteiro de 32 bits ou indisponível e limite de registros.
Campos extras (inclusive message), textos, booleanos como código, quebras de
linha ou dados malformados reprovam o protocolo sem retransmitir stdout/stderr.
Zero é registrado como zero quando recebido; não é convertido em -1043.

Não são impressos mensagens, comprimento de mensagens, args completos, handles,
credenciais, strings de conexão, caminhos ou dados empresariais. A captura
adicional não executa SQL e não altera opções. Exceções da API preservam uma
categoria controlada, sem impedir as tentativas de encerramento.

## Testes e critérios para eventual novo ensaio

Os testes simulam o par correto, estado alternativo, código zero/ausente,
registros múltiplos, coleta parcial, excesso de registros, erro SQL não
relacionado, mensagens/exceções malformadas e tentativas de inserir texto no
protocolo. O cenário HY000/-1043 aos 15,047 segundos continua reprovado.
Exceções com aparência real de pyodbc não fornecem código nativo por parsing.

Para eventual execução conectada:

1. Revisar esta instrumentação e usar exatamente a versão revisada no laboratório
   IBD_M32_LAB / contabil_atual e arquivo físico permitido.
2. Exigir novamente as autorizações gerais e a autorização independente de SET;
   usar modo native completo, com IBD_LAB_TIMEOUT_CONNECT_ONLY=no. Não executar --worker diretamente.
3. Manter SharedMemory, ASTART=NO, pooling desativado, supervisor de 45 segundos,
   um único SET temporário autorizado e uma única espera sintética de 30 segundos.
4. Compartilhar somente as etapas e os campos estruturados adicionais. Não
   ativar tracing ODBC, transcripts ou impressão de exceções para obter mais dados.
5. Aprovar somente com origem SQLGetDiagRecW, cadeia completa não vazia contendo
   exclusivamente (57W01, -1043), tempo entre 14 e 25 segundos, opção efetiva 15,
   timeout ODBC do statement zero, todas as verificações/limpezas e P OK.
6. HY000/-1043, cadeias mistas, coleta incompleta, HYT00/HY008, tempo isolado ou
   morte pelo supervisor continuam reprovando. Qualquer mudança de mapeamento
   exige evidência documental da versão/driver e revisão específica posterior.

Não há autorização automática para repetir o ensaio nesta etapa. Não se libera
o catálogo completo, nem se homologa extração operacional ou SNAPSHOT por esse
resultado. As guardas, os comandos SQL autorizados e as regras de aceite foram
preservados.

## Verificação offline desta etapa

Windows, interpretador da `.venv`: **496 aprovados, 5 ignorados**, incluindo
33 casos novos em `tests/test_lab_timeout_diagnostics.py`. Ruff check,
Ruff format --check e git diff --check aprovados. Permanece o aviso anterior
de depreciação de Starlette/TestClient. Não houve conexão, execução de SET ou
WAITFOR, consulta a dados empresariais, alteração de banco/permissões, commit
ou push. A homologação do diagnóstico real continua pendente.
