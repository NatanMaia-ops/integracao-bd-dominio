# M3.4-B9 — expiração efetiva do timeout ODBC

**Hardening B21:** a execução direta de `--worker` exige agora o desafio
efêmero do supervisor por ambiente e stdin; sem ele não há conexão. A execução
normal continua sujeita ao watchdog de 45 segundos. O desafio não protege contra
controle malicioso do próprio processo Python e não substitui isolamento do
laboratório.

Na M3.4-B13, a abertura do ensaio foi subdividida em B2a–B2d e recebeu um
[probe somente de conexão](diagnostico-conexao-supervisionada.md), sem SET/WAITFOR.
Os resultados B9/B10 abaixo são históricos e usavam o código agregado B2.

Na M3.4-B11 foi preparado um [modo nativo separado](ensaio-timeout-nativo.md),
com autorização própria para SET temporário. O modo ODBC continua padrão e sua
reprovação não aciona o modo nativo automaticamente.

**Atualização M3.4-B10:** o ensaio conectado informado pelo operador foi
reprovado: 15 segundos configurados, 30,656 segundos decorridos e timeout ODBC
não confirmado. Ver [diagnóstico e proposta](diagnostico-timeout-ineficaz.md).
Os comandos conectados abaixo são o roteiro histórico B9, não uma autorização
para repetir a espera ou para configurar opções do servidor nesta etapa.

Ensaio independente, opt-in, exclusivamente no Windows e na cópia descartável
`IBD_M32_LAB / contabil_atual`, arquivo
`C:\IBD-Laboratorio\homologacao-m32\contabil.db`. A implementação foi validada
offline com mocks; **a expiração real ainda depende de execução autorizada**.
Não é coletado pelo pytest comum e não autoriza extração, sender ou sync.

## Mecanismo e documentação

A [SAP SQL Anywhere 17: WAITFOR](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/818048c76ce210148727b1a40f9a5d29.html)
documenta a suspensão da conexão por um intervalo, com verificação periódica de
cancelamento. Não exige privilégios adicionais. A instrução fixa escolhida é:

```sql
WAITFOR DELAY '00:00:30' CHECK EVERY 250
```

`CHECK EVERY` é expresso em milissegundos. Não há loop ocupado, leitura de
tabelas, DML, DDL ou alteração de opções. WAITFOR não é SELECT: sua autorização
é específica e separada do diagnóstico de catálogo, que continua somente SELECT.
A espera ocupa **um worker do servidor**; executar somente uma instância, no
laboratório descartável e sem outras atividades. Não executar no cliente.

O worker reutiliza as guardas e a API nativa de `tests/lab_catalog.py`: exige
Host ausente, driver exato, `LINKS=SharedMemory;ASTART=NO`, autorização explícita,
identidade e arquivo físico exatos. Credenciais contendo delimitadores ODBC são
rejeitadas. Os únicos comandos SQL são a consulta das três propriedades de
identidade e o WAITFOR fixo. Não recebe SQL ou caminhos como argumentos.

Cada statement recebe `SQL_ATTR_QUERY_TIMEOUT = 15` via `SQLSetStmtAttr`, usando
`Cursor.hstmt`, API pública do pyodbc 5.5.0. `SQLGetStmtAttr` confirma 15 antes
da identidade, antes da espera e após a interrupção. Não usa o setter
incompatível `connection.timeout`, SET OPTION ou `request_timeout` como fallback.
`connect(timeout=5)` continua sendo o timeout de login, distinto da execução.

A [especificação ODBC de SQLExecDirect](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlexecdirect-function)
associa `HYT00` à expiração de `SQL_ATTR_QUERY_TIMEOUT`, `HYT01` ao timeout de
conexão e `HY008` a cancelamento. O ensaio aceita somente `pyodbc.Error` com
SQLSTATE exato `HYT00`, sem inspecionar, imprimir ou armazenar a mensagem livre.
Qualquer outro estado reprova, inclusive cancelamento genérico. Se o driver
real usar outro diagnóstico, revisar a evidência e documentação antes de mudar
essa classificação; não ampliar automaticamente a lista de erros aceitos.

O tempo da execução de WAITFOR é medido com `time.monotonic()`. A janela de
aprovação é **14 a 25 segundos**, inclusive: um segundo de tolerância inferior
para granularidade e até dez segundos adicionais para entrega do cancelamento,
sempre abaixo dos 30 segundos da espera. É um critério conservador do ensaio,
não uma garantia de precisão do driver. Erro imediato ou tardio não comprova
o limite de 15 segundos.

## Limite externo e encerramento

A CLI inicia um Python filho com `subprocess.run(timeout=45)`. O prazo de
45 segundos cobre abertura, identificação, espera e limpeza. Não usar o modo
interno `--worker` diretamente: ele é exclusivamente o protocolo do supervisor.
Senhas são herdadas pelo ambiente protegido; não entram nos argumentos do
processo, arquivos ou saída. O ambiente não é uma proteção contra um
administrador local: não habilitar tracing ODBC, transcript ou dumps.

Segundo a [documentação Python 3.12 de subprocess.run](https://docs.python.org/3.12/library/subprocess.html#subprocess.run),
o vencimento do prazo mata e aguarda o processo filho antes de lançar
`TimeoutExpired`. A criação inicial do processo pelo SO não é necessariamente
interrompível; o prazo não é garantia contra falha do próprio sistema operacional.
O supervisor descarta stdout parcial e stderr e nunca os retransmite. Somente
um protocolo JSON pequeno, de campos, etapas e valores restritos é aceito em
memória. Nenhum resultado é gravado em arquivo.

Em todas as saídas normais do worker, inclusive falha do WAITFOR, tenta-se fechar
o cursor, executar rollback e fechar a conexão, independentemente de falhas
nas operações anteriores. Em término forçado pelo supervisor, **rollback e
close não estão comprovados**; o teste é reprovado. Matar o cliente não comprova
cancelamento imediato no servidor. Não repetir automaticamente; verificar o
encerramento da sessão local por procedimento autorizado. Não parar serviços.

## Execução futura autorizada

Após revisão, usar a `.venv` Windows com pyodbc 5.5.0, driver SQL Anywhere 17
64 bits e a instância descartável já iniciada. `IBD_DB_USER` e
`IBD_DB_PASSWORD` devem estar previamente carregados na sessão protegida, sem
valores no histórico. Não presumir privilégio mínimo da conta existente.

O comando abaixo **abre conexão** quando executado pelo operador; não foi
executado nesta etapa. Não usar redirecionamento para arquivo ou transcript.

```powershell
$env:IBD_DB_SERVER = 'IBD_M32_LAB'
$env:IBD_DB_NAME = 'contabil_atual'
$env:IBD_DB_DRIVER = 'SQL Anywhere 17'
Remove-Item Env:IBD_DB_HOST -ErrorAction SilentlyContinue
$env:IBD_LAB_AUTHORIZED = 'yes'
$env:IBD_LAB_TIMEOUT_EXPIRATION_RUN = 'yes'
try {
    & .\.venv\Scripts\python.exe -B tests/lab_timeout.py
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio de timeout reprovado.' }
} finally {
    Remove-Item Env:IBD_LAB_TIMEOUT_EXPIRATION_RUN -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_AUTHORIZED -ErrorAction SilentlyContinue
}
```

Não definir `IBD_LAB_QUERY_TIMEOUT_VERIFIED` nesta etapa: o ensaio não altera
automaticamente a autorização para consulta completa de catálogo.

## Interpretação e critérios objetivos

| Etapa | Resultado esperado |
| --- | --- |
| A | Configuração local e as duas autorizações confirmadas. |
| B1 | String construída, sem impressão de conteúdo. |
| B2 | Conexão aberta com timeout de login 5 e autocommit desativado. |
| B3 | API de statement carregada de System32. |
| B4 | Cursor preparado e atributo configurado/relido como 15. |
| C | Servidor e banco efetivos conferidos. |
| D | Caminho físico conferido e atributo relido antes da espera. |
| T | HYT00 em 14–25 segundos, antes de completar WAITFOR. |
| R | Atributo relido como 15 após a interrupção. |
| J | Cursor fechado. |
| G | Rollback concluído. |
| H | Conexão fechada. |
| P | Filho terminou e protocolo/código de saída são coerentes. |
| X | Somente em falha: limite externo atingido, sempre reprovação. |

A saída contém somente etapas `OK/FALHA`, timeout configurado, tempo da espera
(ou `indisponivel`), confirmação ODBC, categoria restrita `resultado_consulta`
e estado de encerramento. A partir da B10, R também verifica o atributo após T
reprovado quando a chamada retorna; isso não converte a falha em sucesso. Etapas ausentes
não foram comprovadas. Após limite externo, o tempo da espera não está
disponível; não se apresenta 45 segundos como tempo de cancelamento ODBC.

Aprovação exige **todas as etapas A–H (incluindo B1–B4, T, R, J) e P OK**,
`timeout_odbc_confirmado=SIM`, `encerramento=OK` e código de saída zero.
Timeout confirmado com falha de rollback/close ainda reprova o ensaio.
Conclusão normal da espera, erro SQL, perda de conexão, cancelamento genérico,
valor de atributo divergente ou limite externo resultam em código 1.

Este ensaio comprova somente o comportamento observado deste statement, driver
e versão no laboratório. Não homologa todas as consultas nem comprova que um
limite global engloba múltiplos fetches. Não resolve SNAPSHOT OFF, privilégios
excessivos ou situação funcional sem mapeamento. Nenhuma configuração
persistente é alterada.

## Verificações offline

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
& .\.venv\Scripts\python.exe -m ruff check .
& .\.venv\Scripts\python.exe -m ruff format --check .
git diff --check
```

Os testes mockados ficam em `tests/test_lab_timeout.py`: HYT00 e janela de
tempo, retorno normal, erros diferentes, limite externo (inclusive stdout
parcial alegando sucesso), timeout não suportado, releitura do atributo,
guardas de destino/arquivo/autorização e falhas independentes de encerramento.
Também verificam a ausência de segredos na saída e nos argumentos do filho.

Validação desta etapa no Windows com o interpretador da `.venv`: **349 testes
aprovados, 5 ignorados**, incluindo 45 novos casos deste ensaio. Ruff check,
Ruff format --check e git diff --check aprovados. Permanece um aviso de
depreciação de Starlette/TestClient já existente. Nenhum ensaio conectado foi
executado; o pytest foi rodado com `-p no:cacheprovider` para não escrever no
cache local sem permissão.
