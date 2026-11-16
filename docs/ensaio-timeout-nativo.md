# M3.4-B11 — ensaio opt-in de request_timeout

**Hardening B21:** a CLI normal cria um filho supervisionado com desafio
aleatório enviado por ambiente e stdin; `--worker` sem esse desafio falha antes
de abrir conexão. A chamada Python direta ao backend real também exige contexto
do worker. O desafio não é inviolável contra quem controla o processo/ambiente;
serve para impedir uso operacional acidental sem watchdog. Se o pai for
encerrado externamente depois da autenticação do filho, não se pode garantir
que o filho seja terminado. O watchdog de 45 s continua reprovando e descartando
saída parcial quando intervém; rollback/close não são declarados confirmados.
O timeout de `subprocess.run` pode não interromper a fase inicial de criação do
processo pelo sistema operacional; não é um prazo absoluto dessa fase.

**Resultado posterior M3.4-B19, informado pelo operador:** o ensaio nativo
supervisionado foi aprovado na cópia local SQL Anywhere 17.0.11.8360:
`request_timeout=15`, 15,062 s, diagnóstico estruturado `HY000/-1043`, todas
as etapas OK e código de saída 0. O ensaio B17 permanece reprovado pelo critério
vigente na época; a B18 definiu a compatibilidade específica. Este resultado
não libera o catálogo completo, a extração operacional ou SNAPSHOT.

**Revisão M3.4-B18:** a [política de aceite revisada](revisao-aceite-timeout-nativo.md)
considera o par ODBC estruturado HY000/-1043 observado no laboratório como
compatível com o erro nativo documentado 57W01/-1043. A mudança é restrita ao
driver e destino guardados pelo ensaio; não aprova retroativamente a execução
anterior nem libera o catálogo.

**Atualização M3.4-B16:** o ensaio informado terminou em 15,047 segundos sem
confirmar o diagnóstico exigido. Foi preparada a
[classificação com campos estruturados](classificacao-timeout-nativo.md), sem
nova conexão e sem alterar os critérios de aceite.

**Atualização M3.4-B13:** a abertura reportada falhou em B2. Usar primeiro o
[probe supervisionado somente de conexão](diagnostico-conexao-supervisionada.md).
B2 foi subdividido em B2a–B2d. O comando completo abaixo inclui SET/WAITFOR e
não deve ser repetido como diagnóstico mínimo da abertura.

Modo de laboratório **preparado, sem execução conectada nesta etapa**.
Não libera catálogo, extração operacional ou SNAPSHOT. Preserva o modo ODBC
anterior como padrão; não há fallback automático para um comando SET.

## Comando e escopo permitidos

A única alteração de estado admitida por este modo é a instrução fixa:

```sql
SET TEMPORARY OPTION request_timeout = 15
```

Ela não recebe usuário, qualificador PUBLIC, valor ou SQL pela CLI. O modo exige
autorização independente para SET, além das duas autorizações do ensaio anterior.
Não há comandos permanentes, PUBLIC, concessões ou alterações de tabelas.

A [SAP 17, opções temporárias](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/8139bc2f6ce21014a3b19e21891f8725.html)
define que uma opção temporária do usuário vale apenas na conexão atual, em
memória, durante sua existência. Ela não aparece em SYSOPTION. PUBLIC, mesmo
TEMPORARY, teria outro escopo e permanece proibido.

O [manual SAP 17, request_timeout, pp. 782–783](https://help.sap.com/doc/68c565f3ab4f480ea42a59fa2ebd444e/17.0/en-US/SQL-Anywhere-Server-Database-Administration-en.pdf#page=782)
documenta a configuração temporária para a própria conexão sem privilégio
administrativo adicional. O limite é aproximado, por requisição e em segundos
de relógio, não de CPU. O valor vigente no início da requisição é utilizado;
por isso SET e WAITFOR são requisições separadas. A conta existente não passa a
ser considerada de privilégio mínimo por conseguir executar este ensaio.

## Fluxo implementado

1. O supervisor exige `IBD_LAB_AUTHORIZED=yes`,
   `IBD_LAB_TIMEOUT_EXPIRATION_RUN=yes`, `IBD_LAB_TIMEOUT_MODE=native` e
   **`IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED=yes`**. O filho repete as guardas.
2. Usa processo Windows novo, sem connection pooling, antes da primeira
   conexão. Conecta com `autocommit=False`, timeout de login 5,
   `LINKS=SharedMemory;ASTART=NO`. Rejeita Host presente e delimitadores ODBC
   nas credenciais. O modo real falha fora do Windows antes de conectar.
3. Exige driver SQL Anywhere 17, servidor IBD_M32_LAB, banco contabil_atual.
   Consulta a identidade efetiva e exige também o arquivo físico
   `C:\IBD-Laboratorio\homologacao-m32\contabil.db`.
4. Fecha o cursor da identidade antes de executar SET em cursor próprio.
   Nenhum SET ocorre se as verificações anteriores falharem.
5. Lê `SELECT CONNECTION_PROPERTY('request_timeout')` na mesma conexão, em
   outro cursor fechado após uso. Exige exatamente 15, retornado como inteiro
   ou texto `15`; NULL ou qualquer outro valor reprova antes da espera.
6. Cria um statement exclusivo para a espera e configura/relê
   `SQL_ATTR_QUERY_TIMEOUT=0`. Isso isola o mecanismo do servidor: o temporizador
   ODBC não compete pelo mesmo prazo. Zero só é usado no statement sintético
   sob supervisor; os demais cursores mantêm configuração ODBC de 15 segundos,
   ainda sem eficácia de expiração homologada. Falha nessa configuração reprova.
7. Executa **uma única** instrução fixa, sem tabelas do Domínio:
   `WAITFOR DELAY '00:00:30' CHECK EVERY 250`.
8. Após a execução, captura diagnóstico estruturado imediatamente; depois
   confere estabilidade do handle, timeout ODBC ainda zero e request_timeout
   ainda 15 na mesma conexão.
9. Fecha cursores e tenta rollback e close independentemente, inclusive em falhas.
   O supervisor exige término do filho e protocolo/código de saída coerentes.

Os cursores auxiliares também precisam fechar sem erro para aprovar suas etapas.
Não se presume que rollback desfaça a opção temporária: a conexão deve encerrar,
sem voltar para um pool. Nenhum COMMIT é enviado pelo ensaio.

## Diagnóstico nativo e critérios de aceite

O SQL sintético usa `SQLExecDirectW` no handle público do cursor pyodbc. Assim
`SQLGetDiagRecW` lê o diagnóstico antes de possíveis chamadas de limpeza do
wrapper Python. As funções são carregadas do ODBC de System32 com assinaturas
de tamanhos explícitos. Não há offsets privados ou outra dependência.

[SQLGetDiagRec](https://learn.microsoft.com/en-us/sql/odbc/reference/syntax/sqlgetdiagrec-function)
permite obter SQLSTATE e código nativo sem solicitar MessageText. O código
passa NULL para a mensagem, não faz parsing de exceções e não imprime mensagens,
credenciais ou handles. A partir da B16, preserva/imprime somente SQLSTATE e
código nativo estruturados, com formato/tipos validados. Examina no máximo oito registros
e uma sentinela; indisponibilidade, excesso ou mistura de diagnósticos reprova.

A SAP documenta [SQLE_REQUEST_TIMEOUT](https://help.sap.com/docs/SAP_SQL_Anywhere/8534f27c56354283bd00fc8f77adaf94/80c445eb6ce21014adc0b9d88afa6400.html)
como SQLSTATE nativo **57W01**, SQLCODE **-1043**, e estado ODBC 3 **ERROR**.
A aprovação revisada exige simultaneamente:

- SQL_ERROR retornado pela execução, seguido de diagnóstico completo e não vazio
  obtido por SQLGetDiagRecW. Cada registro precisa conter **(57W01, -1043)** ou
  **(HY000, -1043)**. O segundo par é compatibilidade específica observada no
  SQL Anywhere 17.0.11.8360 deste laboratório. Registros que usem os dois pares
  são compatíveis; qualquer terceiro par reprova a cadeia inteira.
- Tempo monotônico da espera entre **14 e 25 segundos**, inclusive. A tolerância
  inferior é um segundo; a superior admite entrega tardia do cancelamento sem
  atingir a duração nominal de 30 segundos.
- Opção do servidor comprovada como 15 antes/depois, statement ODBC comprovado
  como zero, todas as etapas e encerramentos bem-sucedidos, e **P OK**.
- Processo supervisor com saída zero, `timeout_nativo_confirmado=SIM`,
  `timeout_odbc_confirmado=NAO`, `encerramento=OK`.

`HY000` isolado, código diferente de -1043, `HYT00`, `HY008`, conclusão normal,
diagnóstico incompleto ou tempo incompatível não comprovam o timeout do servidor.
O registro HY000/-1043 é evidência ODBC estruturada, não substitui o SQLSTATE
nativo documentado pela SAP. Outros mapeamentos exigem revisão específica.

A interrupção por request_timeout não implica rollback da transação inteira.
O rollback explícito continua necessário. Não há DML/DDL no ensaio.
O WAITFOR ocupa um worker; executar somente uma instância na cópia descartável.
Não executar no servidor do cliente, nem usar carga contábil como gerador de atraso.

## Supervisor e saída

`subprocess.run(timeout=45)` supervisiona **todo o filho**, incluindo abertura,
SET, identificação, espera e limpeza. Se expirar, mata/aguarda o filho e
descarta saída parcial. Retorna X FALHA, confirmação nativa negativa e
encerramento não confirmado. Isso é **reprovação**, mesmo que alguma saída
parcial tenha alegado sucesso. Não prova cancelamento imediato no servidor.
A criação inicial de processo depende do SO e pode exceder o prazo nominal.
Ver [documentação Python de subprocess.run](https://docs.python.org/3.12/library/subprocess.html#subprocess.run).

| Etapa | Verificação |
| --- | --- |
| A | Configuração, modo e três autorizações. |
| B1 | Construção segura da string, sem impressão. |
| B2a / B2b | Importação; pooling desativado antes de enumerar driver no processo 64 bits. |
| B2c / B2d | Configuração recebida coerente; tentativa de conexão ODBC. |
| B3 / B4 | APIs nativas e cursor da identidade com atributo ODBC. |
| C / D | Identidade, banco, arquivo físico e atributo conferidos. |
| I | Cursor da identidade fechado antes do SET. |
| S | SET temporário fixo em cursor próprio, fechado após execução. |
| V | request_timeout efetivo 15 antes da espera. |
| W | Statement da espera com timeout ODBC zero configurado/relido. |
| T | Par de diagnóstico e janela temporal nativos confirmados. |
| R | Releituras do atributo e opção após a espera. |
| J / G / H | Cursor da espera fechado, rollback, conexão fechada. |
| P | Filho terminou, protocolo/modo e código de saída coerentes. |
| X | Prazo externo atingido: reprovação, limpeza não comprovada. |

Saída somente com códigos OK/FALHA, timeout configurado, tempo decorrido,
categoria restrita, origem/SQLSTATE/código nativo estruturados quando disponíveis,
confirmações de mecanismo e estado do encerramento.
Timeout nativo observado com falha de limpeza ainda resulta em saída 1.
Não repetir automaticamente após falha ou término forçado.

## Comando para execução futura autorizada

**Não foi executado nesta etapa.** Este comando abrirá conexão e executará
SET/WAITFOR quando o operador o executar. Usar a `.venv` Windows 64 bits e a
cópia descartável iniciada e conferida. `IBD_DB_USER` e `IBD_DB_PASSWORD` devem
estar previamente carregados em ambiente protegido. Não colocá-los no comando,
histórico, arquivos, transcript ou tracing ODBC.

```powershell
$env:IBD_DB_SERVER = 'IBD_M32_LAB'
$env:IBD_DB_NAME = 'contabil_atual'
$env:IBD_DB_DRIVER = 'SQL Anywhere 17'
Remove-Item Env:IBD_DB_HOST -ErrorAction SilentlyContinue
Remove-Item Env:IBD_LAB_QUERY_TIMEOUT_VERIFIED -ErrorAction SilentlyContinue
$env:IBD_LAB_AUTHORIZED = 'yes'
$env:IBD_LAB_TIMEOUT_EXPIRATION_RUN = 'yes'
$env:IBD_LAB_TIMEOUT_MODE = 'native'
$env:IBD_LAB_TIMEOUT_CONNECT_ONLY = 'no'
$env:IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED = 'yes'
try {
    & .\.venv\Scripts\python.exe -B tests/lab_timeout.py
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio de timeout nativo reprovado.' }
} finally {
    Remove-Item Env:IBD_LAB_REQUEST_TIMEOUT_SET_AUTHORIZED -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_TIMEOUT_CONNECT_ONLY -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_TIMEOUT_MODE -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_TIMEOUT_EXPIRATION_RUN -ErrorAction SilentlyContinue
    Remove-Item Env:IBD_LAB_AUTHORIZED -ErrorAction SilentlyContinue
}
```

Não executar `--worker` diretamente: é protocolo interno do supervisor.
Não definir a flag de homologação do catálogo após sucesso: o programa não a
define, não executa catálogo, não gera snapshot e não chama sender/sync.
Uma espera aprovada não homologa limites de todas as consultas ou múltiplos fetches.
SNAPSHOT OFF, privilégios excessivos e situação funcional sem mapeamento continuam
pendências independentes.

## Verificação offline

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
& .\.venv\Scripts\python.exe -m ruff check .
& .\.venv\Scripts\python.exe -m ruff format --check .
git diff --check
```

`tests/test_lab_request_timeout.py` simula conexão, atributos, execução nativa,
diagnósticos, relógio e subprocessos. Nenhum teste abre SQL Anywhere real.

Validação desta etapa no Windows, pelo interpretador da `.venv`: **428 testes
aprovados, 5 ignorados**, incluindo 65 casos do modo nativo. Ruff check,
Ruff format --check e git diff --check aprovados. Permanece o aviso já existente
de depreciação de Starlette/TestClient. O resultado valida o fluxo com mocks;
a compatibilidade e a expiração reais ainda estavam pendentes na B11; o resultado
posterior B19 está registrado no início deste documento.
