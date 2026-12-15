# M3.4-B7 — timeout de execução do catálogo

**Correção B23-D:** no Windows, o supervisor lança o executável base do CPython
com `__PYVENV_LAUNCHER__` definido somente no ambiente copiado do filho para
preservar a `.venv`. Isso elimina o redirecionador intermediário e mantém o PID
de `Popen` correspondente ao worker. Executável base ausente, inválido ou
indisponível reprova sem fallback. Desafio, observação independente de PPID e
guardas permanecem obrigatórios. Ver a
[validação offline B23-D](correcao-worker-windows-b23-d.md); não houve novo
probe conectado.

**Hardening B21/B23-A:** a CLI normal executa o probe em processo filho com
prazo total de 45 segundos aplicado pelo supervisor. O pai registra seu PID e
o PID retornado por `Popen`; antes de enviar o desafio ao filho, consulta de
forma independente o PPID pelo snapshot de processos do Windows. Divergência,
falha de observação ou filho já encerrado reprovam o ensaio. A saída mostra
somente esses PIDs, o código de saída, o tempo decorrido e a condição de
encerramento; não mostra linhas de comando, credenciais nem saída bruta do filho.
O filho exige desafio
efêmero por ambiente e stdin, além das autorizações e guardas de destino. Execução direta
de `--worker` ou chamada real da API sem supervisor falha antes da conexão.
`IBD_LAB_QUERY_TIMEOUT_VERIFIED=yes` **não é prova** de proteção: a leitura
completa real do catálogo está bloqueada no código, inclusive se essa variável
for definida. O modo `catalog` continua exercitável somente com conexão
simulada nos testes. Um futuro ensaio completo exigirá revisão própria do
timeout da consulta e dos fetches. O watchdog mata/aguarda o filho ao expirar;
nesse caso X FALHA, sem alegar rollback ou close confirmados. O desafio reduz
execução acidental do worker, mas não é uma fronteira contra quem controla o
processo Python e seu ambiente. Se o pai morrer fora do fluxo supervisionado,
o encerramento de um filho já autenticado não está garantido.
O prazo não interrompe necessariamente a criação inicial do
processo no sistema operacional; essa limitação também precisa ser considerada
ao avaliar travamentos antes do início do filho.

Os PIDs podem ser obtidos com a conta que inicia o processo e a API de snapshot
de processos do Windows, sem pedir privilégio administrativo no código. A
disponibilidade efetiva precisa ser verificada no ambiente de homologação: se a
coleta falhar, o desafio não é enviado e o resultado é FALHA. PIDs demonstram
uma relação observada naquele instante, não autenticam o worker contra quem
controla o ambiente/processo. `termination=normal` indica apenas fim do filho;
`termination=forced` indica intervenção do supervisor. Em término forçado,
rollback, `close` e desconexão do servidor **não são comprovados**. Se o
encerramento não puder ser confirmado, `termination=unconfirmed` reprova e
exige inspeção externa do PID antes de qualquer repetição. Saída incompleta,
código de saída divergente, ausência de PID ou falha de observação também
reprovam. Esta implementação e seus testes são offline; não há homologação
conectada do monitoramento nem liberação do catálogo completo.

O snapshot registra uma relação em um instante; o supervisor também consulta o
estado do próprio filho pelo handle de `Popen` antes de liberar o desafio. Se
ele já terminou, a execução reprova mesmo que outro processo apareça com o
mesmo PID no snapshot. Ainda existe uma janela de corrida entre essa consulta
e o envio por stdin; uma falha no envio reprova. Fora do Windows, a observação
independente está indisponível e o probe real falha fechado.

**Atualização B19:** o timeout nativo foi aprovado apenas para o WAITFOR
sintético da cópia local, conforme o
[registro B18/B19](revisao-aceite-timeout-nativo.md). Na B19, o catálogo ainda
não tinha supervisor externo próprio; a eficácia do timeout em sua consulta e
nos fetches não foi homologada. Não definir `IBD_LAB_QUERY_TIMEOUT_VERIFIED=yes` com base
nesse ensaio.

O [ensaio nativo M3.4-B11](ensaio-timeout-nativo.md) é um modo independente,
com autorização para SET temporário, e não libera este catálogo automaticamente.

**Situação M3.4-B10:** a expiração não foi comprovada no ensaio real de WAITFOR,
apesar da configuração/leitura do atributo. O catálogo completo não está
liberado. Ver [diagnóstico do timeout ineficaz](diagnostico-timeout-ineficaz.md).

O ensaio independente de **expiração efetiva**, preparado na M3.4-B9, está em
[ensaio-timeout.md](ensaio-timeout.md). Ele usa WAITFOR sintético, autorização
própria e supervisor externo; não modifica o modo probe/catalog deste script.

O script `tests/lab_catalog.py` está preparado para execução futura e não foi
executado conectado nesta etapa. A falha relatada na M3.4-B2 não pode ser
localizada pela mensagem genérica anterior. A CLI agora mostra somente etapas
e contagem, sem imprimir sequer nomes de tabelas ou colunas. É uma CLI de laboratório, não um teste
conectado a ser coletado pelo pytest comum. Os testes automatizados estão em
`tests/test_lab_catalog.py` e usam exclusivamente mocks.

Na M3.4-B4, a saída relatada foi `A OK`, `B FALHA`, `G OK`, `H OK`.
Na versão M3.4-B3, `connection` só recebia valor depois de `connect()` retornar;
G/H só eram executadas se esse valor existisse. A única operação entre esse
retorno e `B OK` era `connection.timeout = 15`. Portanto, para aquela versão
do script e essa saída, a falha está localizada nessa atribuição, após a
abertura. A causa nativa da rejeição do driver ainda não foi coletada.

O pyodbc 5.5.0 usa `SQL_ATTR_LOGIN_TIMEOUT` no argumento `connect(timeout=5)`.
Já o setter `connection.timeout = 15` chama `SQLSetConnectAttr` com
`SQL_ATTR_CONNECTION_TIMEOUT` e só então atualiza seu estado interno; ao criar
cursores, o pyodbc utiliza esse estado para aplicar `SQL_ATTR_QUERY_TIMEOUT`.
Sucesso do timeout de login não comprova suporte ao atributo pós-abertura.
O ensaio M3.4-B6 confirmou `B2 OK / B3 FALHA / G OK / H OK`: a atribuição foi
rejeitada após abertura bem-sucedida. Isso confirma a incompatibilidade desse
caminho no laboratório, sem identificar o SQLSTATE nativo ou afirmar que todo
tipo de timeout é incompatível.

## Alternativas e mecanismo escolhido

- **Login:** `connect(timeout=5)` limita a abertura via `SQL_ATTR_LOGIN_TIMEOUT`.
  Não limita a execução dos SELECTs.
- **Conexão:** `connection.timeout=15` tenta `SQL_ATTR_CONNECTION_TIMEOUT`,
  rejeitado no laboratório antes de configurar o timeout dos cursores.
- **Statement:** `SQL_ATTR_QUERY_TIMEOUT` é o atributo ODBC de execução.
  O pyodbc 5.5.0 expõe `Cursor.hstmt` publicamente, mas não um setter público
  separado de timeout do cursor. Não usar `cursor.timeout` inventado, atributos
  de statement em `Connection.set_attr` ou offsets privados de memória.
- **request_timeout:** a SAP documenta limite aproximado por requisição,
  incluindo tempo de espera. `SET TEMPORARY OPTION request_timeout = 15`
  afetaria somente a conexão e não persistiria, mas continua sendo SET.
  Não foi adotado porque este ensaio mantém SQL somente SELECT. A opção não
  consta na lista documentada de opções da cláusula OPTION de SELECT.

A implementação candidata usa a biblioteca padrão `ctypes`, o handle público
`hstmt` e a API ODBC de statements do Windows. Carrega `odbc32.dll` somente de
System32, declara assinaturas com tamanhos corretos de ponteiros e aplica
`SQLSetStmtAttr(..., SQL_ATTR_QUERY_TIMEOUT, 15, ...)`. Em seguida usa
`SQLGetStmtAttr` no mesmo handle e exige exatamente 15 segundos. Erro, handle
ausente, zero ou valor substituído diferente causam falha antes do SELECT.
O buffer de leitura é SQLULEN, inicializado em zero. Não há novas dependências,
SET, mudança de opções globais ou persistentes, nem alteração de SNAPSHOT.

Cada cursor recebe o limite antes de executar e tem o atributo relido após
a leitura. A configuração de um cursor não é presumida nos demais. Trata-se
de limite da execução ODBC, não de um prazo global de 15 segundos para toda a
rotina, abertura, múltiplos fetches e encerramento. Não foi demonstrado ainda
que o driver interrompe uma consulta longa: leitura do atributo e SELECT 1
não comprovam expiração efetiva.

Por isso o modo padrão é **probe**, que valida identidade/arquivo e executa
somente SELECT 1 com o atributo configurado e relido. Não consulta o catálogo.
**Histórico B7:** o modo **catalog** exigia `IBD_LAB_CATALOG_MODE=catalog` e
`IBD_LAB_QUERY_TIMEOUT_VERIFIED=yes`; `read_catalog` exigia
`timeout_verified=True`. Esses sinalizadores eram declarações operacionais,
não prova técnica. **Estado B21:** a CLI supervisionada aceita apenas `probe`,
e `diagnose_catalog`/`read_catalog` bloqueiam o backend real em modo `catalog`
mesmo que ambos os sinalizadores sejam fornecidos. A liberação futura exigirá
revisão do limite da consulta e dos fetches, além de nova alteração explícita
do código. Os testes com conexão injetada não demonstram essa eficácia real.

## Comparação estática dos conectores

| Aspecto | Catálogo | database.py / lab_integration.py | lab_snapshot_diagnostic.py |
| --- | --- | --- | --- |
| ServerName / DatabaseName | Construtor compartilhado, nomes locais exatos | Mesmo construtor; guarda local no ensaio | Mesmo construtor e guarda local |
| Transporte | Host ausente e `LINKS=SharedMemory` explícito | Sem Host no laboratório; SharedMemory padrão | Sem Host no laboratório; SharedMemory padrão |
| AutoStart | `ASTART=NO` explícito | Não especificado pelo código | Não especificado pelo código |
| Timeout de login | `connect(timeout=5)` explícito | Não especificado | Não especificado |
| Timeout pós-abertura | `SQL_ATTR_QUERY_TIMEOUT=15` por cursor, com leitura de confirmação | Não configurado | Não configurado |
| Autocommit | `False` explícito em connect | Default pyodbc (`False`) | Default; etapa SNAPSHOT também define `False` |
| Isolamento ODBC | Não solicita SNAPSHOT nem outro nível | Não altera no ensaio de consultas | O roteiro atual usa `set_attr(SA_SQL_ATTR_TXN_ISOLATION, SA_SQL_TXN_SNAPSHOT)` (1908, 32), conforme `saodbc.h` do SDK SQL Anywhere 17 |
| Ordem | Abrir, preparar API, criar cursor e aplicar limite, conferir identidade/arquivo; probe ou catálogo autorizado | Abrir e executar SELECTs | Abrir; ler disponibilidade ou configurar SNAPSHOT e ler propriedades |

O catálogo não usa `Links=ShMem` literalmente: usa `LINKS=SharedMemory`, forma
equivalente documentada pela SAP. Não há evidência para alterar transporte,
nomes, autostart ou autorização por causa da falha já localizada no setter.

## Escopo e SQL

A constante `CATALOG_SQL` no script é a consulta revisada da M3.4-A. Ela usa
`SYS.SYSTAB(table_id, creator, table_name)`,
`SYS.SYSTABCOL(table_id, column_id, column_name, domain_id, nulls)`,
`SYS.SYSUSER(user_id, user_name)` e `SYS.SYSDOMAIN(domain_id, domain_name)`.
Os relacionamentos são os de proprietário, tabela/coluna e tipo básico do catálogo.
Não são consultados conteúdos de tabelas Domínio nem senhas do catálogo.

O filtro de proprietário usa parâmetro ODBC `?` com valor fixo `bethadba`.
Busca tabelas `fo%`, priorizando todas as colunas de `foempregados` e
`forescisoes`; inclui nomes ligados a afastamento, licença, situação, histórico
e movimentação, além de nomes de colunas relacionados a status/inatividade.
Esses padrões são heurísticas: não comprovam função ou significado dos campos.
`domain_name` identifica o tipo básico; não representa um dicionário de códigos
funcionais nem descreve por completo tamanho, precisão ou tipos personalizados.

O SQL fixa `TOP 501` e o cursor lê no máximo 501 linhas. Mais de 500 metadados
causam rejeição integral, sem exibir lista parcial. A consulta ordena primeiro
as duas tabelas prioritárias. Se o limite for excedido, revisar os filtros em
uma etapa posterior; não interpretar o erro como ausência de campos.

## Guardas e encerramento

- Exige `IBD_LAB_CATALOG_RUN=yes` e `IBD_LAB_AUTHORIZED=yes`.
- Aceita somente servidor `IBD_M32_LAB`, banco `contabil_atual`, driver
  `SQL Anywhere 17`, usuário e senha presentes e `IBD_DB_HOST` ausente.
- Reutiliza a guarda local já existente e o construtor de conexão. Rejeita
  delimitadores ODBC (`;`, `{`, `}`), quebras de linha e NUL em credenciais
  para evitar inclusão de parâmetros adicionais. Não contornar essa rejeição;
  suporte a credenciais com esses caracteres exigiria revisão do escape ODBC.
- Acrescenta `LINKS=SharedMemory;ASTART=NO`, sem `DatabaseFile`, `START`, DSN,
  host ou alternativa TCP/IP. Usa conexão sem autocommit, timeout de abertura
  de 5 segundos e timeout de statement de 15 segundos com confirmação por
  SQLGetStmtAttr, sujeito à homologação de eficácia no driver real.
- Antes do catálogo executa somente:

  ```sql
  SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File');
  ```

  Confere os nomes exatos e o caminho Windows
  `C:\IBD-Laboratorio\homologacao-m32\contabil.db`. Ausência ou divergência
  impede a consulta ao catálogo. A comparação respeita a equivalência usual
  de caixa/separadores de caminhos Windows; não lê nem abre o arquivo `.db`.
- Fecha os cursores, tenta rollback e sempre tenta fechar a conexão, mesmo
  quando o rollback falha. Falhas de limpeza não apagam a falha original.
  Erros de configuração, ODBC e consulta são controlados,
  sem propagar mensagens brutas. Se a abertura falhar, não existe conexão
  retornada para o script encerrar.
- Não habilita SNAPSHOT e não altera isolamento operacional. Não produz JSON
  de snapshot, arquivos de resposta ou logs; emite somente códigos e contagem
  no terminal. A função `read_catalog` não retorna linhas quando qualquer etapa
  falha e agora exige confirmação adicional da homologação do timeout.

## Códigos e investigação

| Código | Operação | Verificação após FALHA |
| --- | --- | --- |
| A | Configuração e autorização | Conferir sinalizadores, modo probe/catalog, homologação de timeout para modo catalog, destino exato e Host ausente. Não imprimir valores. |
| B1 | Construção da string de conexão após validação A | Conferir o construtor sem imprimir a string. Falha aqui não abre conexão. |
| B2 | Importação de pyodbc e abertura `connect(timeout=5, autocommit=False)` | Conferir ambiente Python, driver 64 bits e autenticação ODBC. dbping aprovado não comprova esse caminho Python. |
| B3 | Preparação da API nativa de statements | Verificar Windows, System32 e disponibilidade das funções ODBC. Não aplica mais o setter incompatível de conexão. |
| B4 | Cursor da identidade e configuração/leitura do timeout | Falhar se o handle, SQLSetStmtAttr ou SQLGetStmtAttr não forem suportados ou não confirmarem 15. Nenhum SELECT executou ainda. |
| C | Consulta da identidade e validação de servidor/banco | Conferir disponibilidade das propriedades e os nomes da instância. Não contornar a validação. |
| D | Validação do arquivo físico | Reconfirmar o arquivo da cópia descartável; não substituir o caminho permitido sem nova revisão. |
| E | Execução, leitura, conversão e fechamento do cursor do catálogo | Revisar disponibilidade e permissões das quatro visões, colunas, sintaxe e timeout. O código não distingue esses motivos internos dentro de E. |
| F | Até 500 metadados | Se excedido, revisar e restringir os filtros em nova etapa. Não ampliar o limite nem imprimir linhas parciais automaticamente. |
| T | SELECT 1 no modo probe | Configurar e reler timeout em cursor próprio. T OK não autoriza automaticamente o modo catalog nem comprova expiração real. |
| G | Rollback | Interromper o ensaio e investigar encerramento da transação. H ainda será tentado. |
| H | Fechamento da conexão | Investigar liberação de recursos; não considerar o ensaio concluído. |

Somente etapas efetivamente executadas aparecem, cada uma com `OK` ou `FALHA`.
Após falha de C a F, o script interrompe as leituras e tenta G e H; uma falha
de G não impede H. Falha em B3/B4 também tenta G/H; falha em B1/B2 não tem
conexão retornada para encerrar.
Ausência de etapa na saída significa que ela não foi executada.

`total_metadados_lidos` aparece somente se a leitura do catálogo for concluída.
O valor 501 é a sentinela do limite: significa **pelo menos 501** metadados que
correspondem aos filtros, não o total completo do catálogo. Zero significa
nenhuma linha visível correspondente aos filtros, sem provar ausência de
informação funcional. Falhas em G/H podem coexistir com uma contagem disponível.
O processo retorna código 1 quando há falha, e zero se todas as etapas terminam
com sucesso.

Exemplo sintético de sucesso do ensaio mínimo, sem consultar catálogo:

```text
A OK
B1 OK
B2 OK
B3 OK
B4 OK
C OK
D OK
T OK
G OK
H OK
```

A autorização de laboratório não comprova privilégio mínimo. Antes da execução,
o operador deve confirmar que o banco descartável esperado está em funcionamento,
que a conta está autorizada e que não há gravação automática do terminal ou
tracing ODBC com segredos. Não ativar logs para investigar falhas deste ensaio.

## Execução futura no Windows

Usar a `.venv` com dependências de desenvolvimento, após revisão do ensaio.
`IBD_DB_USER` e `IBD_DB_PASSWORD` devem estar previamente definidos na sessão
protegida; não colocar valores no comando, no repositório ou na saída.

```powershell
$env:IBD_DB_SERVER = 'IBD_M32_LAB'
$env:IBD_DB_NAME = 'contabil_atual'
$env:IBD_DB_DRIVER = 'SQL Anywhere 17'
Remove-Item Env:IBD_DB_HOST -ErrorAction SilentlyContinue
$env:IBD_LAB_AUTHORIZED = 'yes'
$env:IBD_LAB_CATALOG_RUN = 'yes'
$env:IBD_LAB_CATALOG_MODE = 'probe'
Remove-Item Env:IBD_LAB_QUERY_TIMEOUT_VERIFIED -ErrorAction SilentlyContinue
try {
    & .\.venv\Scripts\python.exe -B tests/lab_catalog.py
    if ($LASTEXITCODE -ne 0) { throw 'Diagnóstico não concluído.' }
} finally {
    Remove-Item Env:IBD_LAB_CATALOG_RUN -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_AUTHORIZED -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_CATALOG_MODE -ErrorAction SilentlyContinue
}
```

Não usar redirecionamento de saída, transcript ou opções de captura em arquivo.
A saída do probe supervisionado contém somente códigos A–H (com B1–B4),
`P OK`/`P FALHA` ou `X FALHA`, `OK`/`FALHA` e a contagem, quando disponível.
Não contém valores das propriedades nem linhas do catálogo. Nome sugestivo e
nulabilidade não definem regra trabalhista; nenhuma coluna será usada para
classificar empregados até validar sua semântica e seus códigos em outra etapa.

## Validação offline desta etapa

Na M3.4-B1, a suíte Windows tinha 269 aprovados e 5 ignorados. Na M3.4-B3 foram
adicionados testes simulados das categorias A–H, falhas simultâneas de consulta
e limpeza, configuração inválida, limites zero/500/501 e saída sem metadados.
Os ensaios conectados não foram executados. Permissões reais, compatibilidade
do SQL e resultados do catálogo continuam pendentes do ensaio autorizado na
cópia local; mocks não identificam qual categoria ocorreu na M3.4-B2.

Resultado M3.4-B3 no Windows com Python 3.12.14: 39 casos de catálogo aprovados;
suíte completa com 282 aprovados e 5 ignorados. Ruff check, Ruff format --check
e git diff --check aprovados. Permanece o aviso de depreciação do TestClient.

Resultado M3.4-B5 no Windows com Python 3.12.14: 43 casos de catálogo aprovados;
suíte completa com 286 aprovados e 5 ignorados. Ruff check, Ruff format --check
e git diff --check aprovados. O setter de timeout foi reproduzido com
PropertyMock, incluindo o bloqueio de criação de cursor após sua falha;
nenhuma conexão real foi aberta nesta etapa.

Resultado M3.4-B7 no Windows com Python 3.12.14: 61 casos de catálogo aprovados;
suíte completa com 304 aprovados e 5 ignorados. Ruff check, Ruff format --check
e git diff --check aprovados. Os novos testes usam API nativa simulada e cobrem
configuração/leitura, valores alterados, recurso não suportado, handle ausente,
timeouts de execução/fetch, falha fechada, encerramento e separação probe/catalog.
São evidências de código, não homologação do cancelamento no SQL Anywhere.

## Referências oficiais SAP SQL Anywhere 17

- [SYSTAB](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/3bea93c06c5f1014a83df5f526a8a9d2.html).
- [SYSTABCOL](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/3beaa3956c5f1014883cb0c3e3559cc9.html?version=17.0).
- [SYSUSER](https://help.sap.com/docs/SAP_SQL_Anywhere/a3e900ad39b94d689987e838835f39fe/3beae8f36c5f1014934e95d440287134.html?version=17.0.01).
- [SYSCOLUMNS: definição que demonstra os relacionamentos com os tipos do catálogo](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/3be74eee6c5f1014a3def3d1f8953400.html?locale=ja-JP).
- [CommLinks / SharedMemory](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/8144b0586ce210149580845ffd80ac4f.html).
- [AutoStart](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/812d020c6ce210148120d10b961a37ea.html?version=17.0).
- [Propriedades do banco: Name e File](https://help.sap.com/docs/PRODUCT_ID/61ecb3d4d8be4baaa07cc4db0ddb5d0a/3bc6a5766c5f1014a1b8e1f06f9b86e0.html?version=17.0).
- [pyodbc 5.5.0: Connect e Connection_settimeout](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/connection.cpp).
- [pyodbc 5.5.0: Cursor e SQL_ATTR_QUERY_TIMEOUT](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/cursor.cpp).
- [pyodbc 5.5.0: API pública Cursor.hstmt](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/pyodbc.pyi).
- [ODBC: SQLSetStmtAttr e SQL_ATTR_QUERY_TIMEOUT](https://learn.microsoft.com/pt-br/sql/odbc/reference/syntax/sqlsetstmtattr-function).
- [ODBC: SQLGetStmtAttr, buffer SQLULEN e verificação de valores substituídos](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlgetstmtattr-function).
- [SAP SQL Anywhere 17: request_timeout, páginas 782–783](https://help.sap.com/doc/68c565f3ab4f480ea42a59fa2ebd444e/17.0/en-US/SQL-Anywhere-Server-Database-Administration-en.pdf#page=782).
- [SAP SQL Anywhere 17: opções permitidas em OPTION](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/8139b2da6ce21014a9ad8c96fb900d23.html).
