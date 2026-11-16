# M3.4-B13 — falha B2 no processo supervisionado

## O que está comprovado

Resultado informado pelo operador: `A OK / B1 OK / B2 FALHA / P OK`, modo nativo,
consulta não executada e timeout nativo não confirmado. Não houve nova conexão
nesta etapa. A causa específica do erro ODBC **continua sem comprovação**.

Na versão B11, B2 fazia duas operações: `pyodbc.pooling = False` e
`pyodbc.connect(..., autocommit=False, timeout=5)`. Importar pyodbc ocorria no
topo do módulo, antes de A. Portanto, importação inicial ausente não explica
aquela saída específica, e falhas de ctypes, cursor, SET, request_timeout ou
WAITFOR ainda não tinham sido alcançadas. A importação agora é tardia para
permitir diagnóstico seguro de falhas futuras de módulo/DLL em B2a.

Não apareceram G/H porque connect não devolveu uma conexão ao código chamador.
P OK significa somente que o filho terminou e seu protocolo/código de saída são
coerentes. Não significa que a conexão ou o ensaio foram aprovados.

## Comparação estática

| Item | `lab_catalog.py` probe | `lab_timeout.py` native |
| --- | --- | --- |
| Construtor | `database.build_connection_string(config)` | O mesmo. |
| Driver / servidor / banco | Valores exatos da guarda local | Os mesmos. |
| LINKS / autostart | Acrescenta `LINKS=SharedMemory;ASTART=NO` | Exatamente o mesmo sufixo. |
| Host | Proibido | Proibido. |
| Credenciais | `DatabaseConfig.from_env()`, valores protegidos | Mesmo carregador, executado no filho. |
| Login | `timeout=5` | `timeout=5`. |
| Autocommit | `False` | `False`. |
| Pooling | Não o modifica explicitamente | Desativa antes do primeiro ambiente ODBC no filho. |
| Processo | Execução direta pelo operador | Novo processo com o mesmo `sys.executable` do supervisor. |
| Ambiente | Sessão que iniciou o probe | Cópia completa de `os.environ` encaminhada por `env=...`. |
| Atributos de statement | Somente depois da abertura | Também somente depois da abertura. |

`lab_integration.py` usa `database.open_connection()` e o construtor compartilhado,
mas esse caminho geral não acrescenta o sufixo nem define explicitamente timeout
de login/autocommit. Não é um controle equivalente ao probe atual; não foi alterado.
`lab_request_timeout.py` não abre conexão e só é usado após B2 e as guardas físicas.

Não foi encontrada diferença comprovada de string/argumentos entre os dois
probes comparáveis. A desativação de pooling é necessária para não reutilizar
a sessão com opção temporária; não foi removida nem é tratada como causa confirmada.
Um processo novo também começa sem conexões anteriores que possam ser reutilizadas.

O [pyodbc 5.5.0](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/pyodbcmodule.cpp)
mostra que `drivers()` pode alocar o ambiente ODBC. Por isso, na nova instrumentação,
pooling é desligado **antes de enumerar drivers**, e não somente antes de connect.
A API de enumeração está na [interface oficial da versão](https://github.com/mkleehammer/pyodbc/blob/5.5.0/src/pyodbc.pyi).

O [Python subprocess](https://docs.python.org/3.12/library/subprocess.html#subprocess.Popen)
documenta que `env` substitui o ambiente herdado. A CLI passa uma cópia completa,
incluindo PATH/SystemRoot e variáveis IBD, sem imprimir seus valores. Credenciais
definidas somente em outra sessão, outro usuário ou depois de iniciar o comando
não são automaticamente obtidas pelo filho. O código não troca o interpretador
do supervisor; se o probe anterior usou outro Python, essa comparação depende
do comando realmente utilizado pelo operador.

## Instrumentação aplicada

| Etapa | Significado | Ação após falha |
| --- | --- | --- |
| B2a | Importar pyodbc no processo filho. | Conferir `.venv`/módulo e suas dependências de DLL, sem reinstalar ou imprimir caminhos automaticamente. |
| B2b | Preparar pooling, exigir Python 64 bits e driver exato visível nesse processo. | Conferir arquitetura e instalação ODBC correspondentes; não conectar com outro driver como fallback. |
| B2c | Comparar configuração carregada com as seis variáveis recebidas pelo filho, somente em memória. | Recarregar configuração protegida na mesma sessão. Não imprimir valores ou hashes de credenciais. |
| B2d | Chamar connect uma única vez, com os mesmos parâmetros anteriores. | Usar a categoria controlada do diagnóstico e revisar o laboratório. Não repetir automaticamente. |

As etapas substituem B2 no ensaio de timeout; `lab_catalog.py` mantém sua
interface anterior. A guarda A continua anterior à abertura: configuração
malformada ou destino não autorizado pode falhar ali antes de B2c. B2c confirma
coerência de carregamento, **não** validade da senha ou privilégios da conta.
Nos testes a configuração e o backend são injetados; na CLI a conferência usa
sempre o ambiente recebido pelo worker.

B2b OK comprova processo de 64 bits e nome exato registrado/visível ao processo;
não prova que a DLL do driver e todas as suas dependências conseguirão carregar.
Nenhuma lista de drivers, versão, caminho de executável, variável ou segredo é
impressa. As mensagens são apenas códigos e resultados controlados.

Em B2d, somente SQLSTATE exato de `pyodbc.Error` é convertido para categorias
fixas, sem examinar mensagens livres. Não há saída do SQLSTATE bruto:

| Diagnóstico reconhecido | `falha_conexao` |
| --- | --- |
| IM002 / IM003 | `driver_ou_dsn_indisponivel` / `driver_nao_carregado` |
| IM014 | `arquitetura_incompativel` |
| 28000 | `autenticacao_rejeitada` |
| HYT00 / HYT01 | `timeout_na_abertura` |
| 08001 / 08S01 | `conexao_indisponivel` / `comunicacao_interrompida` |
| Outros, inclusive HY000 | `erro_nao_classificado` |

As categorias seguem a [referência ODBC SQLDriverConnect](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqldriverconnect-function).
São classificações do erro reportado, não explicações adicionais inventadas:
08001, por exemplo, não distingue servidor parado, nome não localizado ou outra
falha da origem. HY000 com texto semelhante a outro erro continua não classificado.
Não reduzir credenciais, autenticação ou guardas para contornar uma falha.

Hipóteses ainda abertas: autenticação rejeitada pelo driver, instância local
indisponível no momento, limite de login atingido, dependência do runtime/driver
ou diferenças da sessão/interpretador em relação ao probe bem-sucedido.
Não há evidência para atribuir o problema ao subprocesso ou ao pooling.

## Próximo ensaio mínimo: somente conexão e identidade

Foi acrescentado `IBD_LAB_TIMEOUT_CONNECT_ONLY=yes`. Ele mantém o supervisor de
45 segundos, a desativação de pooling do perfil nativo, SharedMemory, ASTART=NO,
as autorizações gerais e todas as guardas de identidade/arquivo físico.
Depois de D, encerra o fluxo com cursor.close, rollback e close, **antes do SET**.
Não executa SELECT 1, catálogo, SET ou WAITFOR. Mesmo que a flag de SET esteja
presente, esse probe não avança ao modo completo.

A flag independente de SET continua obrigatória para o modo nativo completo;
o probe não a exige porque não pode executar SET. Valor diferente de yes/no
para CONNECT_ONLY falha fechado, evitando que um erro de digitação habilite
silenciosamente o modo completo. O supervisor confere o tipo de ensaio retornado
pelo filho para impedir confusão entre aprovação de conexão e aprovação de timeout.

**Comando futuro, não executado nesta etapa.** Usar a mesma `.venv` Windows 64 bits
do probe aprovado. Usuário e senha devem estar previamente carregados de forma
protegida na mesma sessão; não colocá-los no comando ou no histórico. Não usar
transcript, tracing ODBC ou redirecionamento de saída para arquivo.

```powershell
$env:IBD_DB_SERVER = 'IBD_M32_LAB'
$env:IBD_DB_NAME = 'contabil_atual'
$env:IBD_DB_DRIVER = 'SQL Anywhere 17'
Remove-Item Env:IBD_DB_HOST -ErrorAction SilentlyContinue
Remove-Item Env:IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED -ErrorAction SilentlyContinue
Remove-Item Env:IBD_LAB_QUERY_TIMEOUT_VERIFIED -ErrorAction SilentlyContinue
$env:IBD_LAB_AUTHORIZED = 'yes'
$env:IBD_LAB_TIMEOUT_EXPIRATION_RUN = 'yes'
$env:IBD_LAB_TIMEOUT_MODE = 'native'
$env:IBD_LAB_TIMEOUT_CONNECT_ONLY = 'yes'
try {
    & .\.venv\Scripts\python.exe -B tests/lab_timeout.py
    if ($LASTEXITCODE -ne 0) { throw 'Diagnóstico de conexão não concluído.' }
} finally {
    Remove-Item Env:IBD_LAB_TIMEOUT_CONNECT_ONLY -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_TIMEOUT_MODE -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_TIMEOUT_EXPIRATION_RUN -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_AUTHORIZED -ErrorAction SilentlyContinue
}
```

Sucesso esperado: A, B1, B2a–B2d, B3, B4, C, D, J, G, H e P OK;
`resultado_consulta=conexao_confirmada`, tempo da espera indisponível,
`timeout_nativo_confirmado=NAO`, `encerramento=OK` e saída zero. Os 15 segundos
exibidos são a configuração do statement de identidade; nenhum request_timeout
é configurado nesse probe. Aprovação não homologa o timeout nativo ou o catálogo.

Falha em qualquer etapa, encerramento ou limite externo resulta em saída 1.
X FALHA significa intervenção do supervisor e limpeza não comprovada. Não
reiniciar serviços, trocar protocolos ou repetir automaticamente para investigar.
Compartilhar somente a saída categorizada, sem imprimir a configuração.

## Validação offline

`tests/test_lab_timeout_connection.py` usa módulo ODBC, lista de drivers,
conexões, cursores, subprocessos e ambiente sintéticos. Os testes anteriores
de timeout também passaram a simular a enumeração, preservando independência
da instalação ODBC e compatibilidade dos testes offline entre sistemas.

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
& .\.venv\Scripts\python.exe -m ruff check .
& .\.venv\Scripts\python.exe -m ruff format --check .
git diff --check
```

Resultado desta etapa no Windows com a `.venv`: **463 aprovados, 5 ignorados**,
incluindo 35 casos novos de diagnóstico da abertura. Ruff check, Ruff format
--check e git diff --check aprovados. Permanece o aviso anterior de depreciação
de Starlette/TestClient. Nenhuma conexão, SET ou WAITFOR foi executado; não houve
alteração de banco, configuração de servidor, commit ou push.
