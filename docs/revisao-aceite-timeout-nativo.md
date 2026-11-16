# M3.4-B18 — revisão do aceite do timeout nativo

**Atualização B19, informada pelo operador:** o novo ensaio no laboratório
SQL Anywhere 17.0.11.8360 terminou com `request_timeout=15`, tempo de 15,062 s,
`SQLGetDiagRecW` com `HY000/-1043`, todas as etapas OK e código de saída 0.
Isso homologa o ensaio nativo **somente nessa cópia e nesse driver**. A B17
permanece reprovada historicamente; a B18 revisou o critério, sem aprovar a B17
retroativamente. Nenhuma conexão foi aberta para esta atualização documental.

## Evidência e significado dos campos

A [SAP SQL Anywhere 17, SQLE_REQUEST_TIMEOUT](https://help.sap.com/docs/SAP_SQL_Anywhere/8534f27c56354283bd00fc8f77adaf94/80c445eb6ce21014adc0b9d88afa6400.html)
documenta SQLCODE **-1043**, SQLSTATE **57W01** e estado **ODBC 3 = ERROR**.
O texto `ERROR` nessa tabela não é um SQLSTATE ODBC de cinco caracteres e não
comprova, por si só, que a API retornará `HY000`. A
[API SQLGetDiagRec](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlgetdiagrec-function?view=sql-server-ver15)
retorna SQLSTATE e código nativo em campos separados de cada registro; o driver
pode representar o erro do servidor com SQLSTATE ODBC distinto. O código nativo
permanece necessário para distinguir esse erro de outros erros gerais.

O operador informou **evidência conectada anterior à revisão**, obtida no
SQL Anywhere 17.0.11.8360 da cópia IBD_M32_LAB / contabil_atual:

| Campo informado | Valor |
| --- | --- |
| `request_timeout` | 15 segundos |
| Tempo da espera | 15,062 segundos |
| Origem | SQLGetDiagRecW |
| Categoria anterior | `sqlstate_divergente` |
| Registro 1 | SQLSTATE ODBC `HY000`, código nativo `-1043` |
| Encerramento | OK |

A execução foi **reprovada segundo a política então vigente**. A proximidade
temporal e o código -1043 são evidências fortes da ação de `request_timeout`, mas
esta revisão offline não reexecuta nem reclassifica formalmente todo o protocolo
da execução anterior. O par HY000/-1043 é aceito apenas como compatibilidade do
driver e do ambiente de laboratório acima, nunca como regra SQL Anywhere geral.

## Política revisada para uma nova confirmação

O aceite exige **todas** as condições seguintes, avaliadas em uma execução
supervisionada completa e autorizada:

1. Guarda local e identidade efetiva de servidor, banco e arquivo físico
   aprovadas; SharedMemory, ASTART=NO, driver SQL Anywhere 17 de 64 bits e sem
   pooling. Nenhum Host remoto.
2. `SET TEMPORARY OPTION request_timeout = 15` aplicado somente na conexão
   atual, mediante autorização específica; `CONNECTION_PROPERTY` igual a 15
   imediatamente antes e após o WAITFOR. Timeout ODBC do statement da espera
   configurado e relido como zero.
3. Uma espera sintética de 30 segundos retorna **SQL_ERROR**, entre **14 e 25
   segundos** medidos por relógio monotônico. Duração isolada não basta.
4. SQLGetDiagRecW lê imediatamente a cadeia completa, não vazia, com no máximo
   oito registros e `SQL_NO_DATA` ao fim. Em **cada** registro, o par estruturado
   `(SQLSTATE ODBC, código nativo)` é `(57W01, -1043)` ou `(HY000, -1043)`.
   Mistura apenas desses dois pares é compatível; qualquer outro registro,
   mesmo se acompanhado de um par correto, reprova.
5. Todas as etapas A–D, I/S/V/W/T/R, J/G/H e P retornam OK. O cursor é fechado,
   há rollback explícito e close; o supervisor termina normalmente, sem matar
   o processo. O resultado é `timeout_nativo`; `odbc_timeout` permanece falso.

Reprovam expressamente `HY000` sem `-1043`, código nativo ausente/zero/diferente,
SQLSTATE inválido, coleta incompleta, registros conflitantes, HYT00, HY008,
conclusão normal, cancelamento externo, tempo fora da janela, opção alterada,
falha de guarda, falha de limpeza ou watchdog forçado. Não há parsing de texto
ODBC/pyodbc nem aceitação por tempo apenas. O supervisor valida tipos, campos,
origem e categoria antes de imprimir somente os códigos estruturados permitidos.

## Escopo da homologação

Os testes novos são simulados e demonstram a política, inclusive rejeição de
pares conflitantes e de controles ausentes. Na B19, o operador informou o
resultado conectado acima, sem incluir dados pessoais. A homologação se limita
à interrupção desse WAITFOR sintético; não demonstra limites de outras consultas
nem de múltiplos fetches. Não há autorização implícita para repetir SET/WAITFOR,
ativar catálogo, extrair dados ou usar o servidor do cliente. A aprovação da B19
também não remove o bloqueio SNAPSHOT nem homologa extração operacional.
