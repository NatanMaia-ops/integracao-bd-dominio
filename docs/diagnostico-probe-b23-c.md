# IBD-5 — M3.4-B23-C: falha inicial do probe

Registro histórico da B23-C. A proposta foi implementada posteriormente na
[B23-D](correcao-worker-windows-b23-d.md), com validação offline adicional.

## Conclusão

Há um defeito reproduzido offline no lançamento pela `.venv` Windows com
Python 3.12.14: `Popen([sys.executable, ...])` cria um redirecionador; o Python
que executa o worker é outro processo, filho desse redirecionador.
`accept_child()` exige que o pai imediato do worker seja o supervisor e rejeita
esse arranjo antes de ler o desafio por stdin. O worker devolve A FALHA e código
1; o supervisor aceita a coerência dessa resposta e acrescenta P OK.

Isso explica integralmente a saída informada. É uma hipótese forte para o
ensaio original, não identificação retrospectiva inequívoca: aquele registro
não contém o PID/PPID visto de dentro do worker nem o motivo da rejeição.
Não se consultou o ambiente protegido da sessão original.

Reprodução local, apenas com `lab_supervisor` importado no filho:

```text
supervisor_pid=5600
popen_pid=31028
observed_parent_pid=5600
worker_pid=26480
worker_parent_pid=31028
parent_matches=false
stdin_is_tty=false
accepted=false
```

O pai observou corretamente seu filho 31028; a checagem interna foi executada
em 26480, cujo pai era 31028. Não houve importação de pyodbc, conexão ou SQL.

## Inspeção e caminhos de A FALHA

Foram inspecionados `tests/lab_catalog.py`, `tests/lab_supervisor.py`, a guarda
`local_lab_destination_allowed` em `tests/lab_integration.py`, `DatabaseConfig`,
`build_connection_string`, `rows_to_dicts`, os imports transitivos e os testes
de catálogo, supervisão, guarda, configuração e conexão. Os imports não abrem
conexão; o teste conectado de `lab_integration.py` não foi executado.

| Local | Condições agrupadas como A FALHA | Antes da tentativa de conexão? |
| --- | --- | --- |
| `main` | Argumentos diferentes de nenhum argumento ou somente `--worker`. | Sim. |
| `_run_catalog` (executor auxiliar) | `IBD_LAB_CATALOG_RUN` diferente de `yes`; exceção em `DatabaseConfig.from_env`; ou resultado A de `diagnose_catalog`. | Sim, para as rejeições explícitas. |
| `run_isolated`, antes de Popen | RUN diferente de `yes`; configuração inválida; autorização/destino rejeitados; delimitadores de autenticação; modo diferente de `probe`. | Sim; nem cria filho. |
| `_worker`, desafio | `accept_child()` retorna False. | Sim; nem lê configuração. |
| `_worker`, configuração | Exceção em `DatabaseConfig.from_env()`. | Sim. |
| `diagnose_catalog`, etapa A | `_validate_config` rejeita; modo fora de `probe`/`catalog`; `catalog` sem `timeout_verified is True`; backend real sem `_SUPERVISED_WORKER`; backend real em `catalog`, mesmo com timeout declarado. | Sim; antes de B1. |
| `_worker`, captura genérica | Qualquer `Exception` que escape de `from_env`/`diagnose_catalog` vira novamente A FALHA. | A origem deve ser verificada; essa captura pode apagar uma etapa se houver exceção inesperada fora da contenção normal do diagnóstico. |

`DatabaseConfig` rejeita servidor/banco/driver não string ou vazios após strip;
usuário/senha fornecidos separadamente; e usuário/senha/host presentes mas não
strings ou vazios após strip. Ambos usuário/senha ausentes passam no construtor,
mas são rejeitados pela guarda do laboratório.

`_validate_config` exige autorização exatamente True, servidor `IBD_M32_LAB`,
banco `contabil_atual`, driver `SQL Anywhere 17`, host exatamente None e usuário
e senha presentes. Não normaliza caixa nem espaços desses nomes. Host vazio
também não equivale a ausente: é inválido no construtor. Usuário/senha com
qualquer um de `;`, `{`, `}`, CR, LF ou NUL são rejeitados. Não se deve alterar
credenciais nem remover essa guarda para contornar a falha.

`accept_child` retorna False para:

- desafio ausente, comprimento diferente de 64 ou caracteres fora de hex
  minúsculo;
- PID de pai ausente/não decimal, mais de 10 caracteres ou diferente de
  `os.getppid()`;
- stdin de terminal;
- exceção em `readline(66)`;
- conteúdo lido diferente do desafio seguido de LF: inclui EOF, truncamento,
  desafio divergente ou sufixo indevido.

Erros lançados fora do try de `readline`, por exemplo em `isatty()` ou em
`compare_digest()` com entrada não ASCII, não viram False nessa função. Como
`accept_child()` está fora do try do worker, esses erros normalmente quebram o
protocolo e produzem P FALHA no pai, não o A FALHA/P OK relatado.

## O que a saída restringe

Com esta versão do código, P OK após A FALHA demonstra que:

1. As pré-condições do pai passaram: configuração, RUN, AUTHORIZED, destino,
   caracteres de autenticação e modo probe. Uma rejeição ali retornaria apenas
   A FALHA, sem filho nem P OK.
2. O pai criou e observou seu filho, encontrou-o ainda ativo antes da liberação,
   enviou stdin e obteve término dentro do prazo.
3. O filho devolveu JSON aceito por `_safe_result`, contendo A FALHA e total
   None, com código 1 coerente com `_approved` falso.

P OK não comprova que o desafio foi aceito pelo worker. A resposta de rejeição
do desafio é JSON válido. `termination=normal` significa término sem kill pelo
supervisor, incluindo término com código 1. A CLI também termina em 1; a segunda
linha `exit_code=1` pode ser de um executor externo, pois `main` imprime esse
campo apenas uma vez. O tempo curto é compatível com rejeição inicial, mas não
identifica sua causa sozinho.

O pai copia o ambiente e `from_env()` no worker lê as mesmas chaves, sem carregar
`.env`. Falta de exportação na sessão inicial seria detectada antes de Popen.
Uma divergência somente no filho exigiria mudança no startup/ambiente/imports,
ou código diferente; não há evidência disso. A autorização aqui é o sinalizador
local, não autenticação pelo servidor. Senha incorreta, servidor desligado,
driver ausente ou erro de importação de pyodbc pertenceriam a B2; API de timeout
a B3/B4; identidade e arquivo a C/D. Esses motivos não explicam uma rejeição
explícita de A no fluxo normal.

## Menor correção proposta, ainda não aplicada ao executor

Usar no lançamento Windows a mesma estratégia da biblioteca padrão local,
`multiprocessing.popen_spawn_win32.Popen`: executar `sys._base_executable` e
passar `__PYVENV_LAUNCHER__=sys.executable` somente no ambiente copiado do filho.
Isso evita o processo intermediário e preserva a `.venv` e suas dependências.
O teste offline confirmou ambos os efeitos neste ambiente.

Alteração localizada em `run_isolated`, depois de `prepare_child(environment)`:

```python
python_executable = sys.executable
if sys.platform == "win32" and os.path.normcase(sys.executable) != os.path.normcase(
    sys._base_executable
):
    python_executable = sys._base_executable
    child_environment["__PYVENV_LAUNCHER__"] = sys.executable
```

No argumento de Popen, substituir somente `sys.executable` por
`python_executable`. A estratégia usa detalhes do CPython e precisa ser
revalidada se o runtime mudar. O antecedente está documentado também no
[rastreador oficial do CPython](https://bugs.python.org/issue38905); a
implementação de referência foi lida diretamente na stdlib Python instalada.

Manter desafio, comparação de pai imediato, observação independente do PID,
checagem de processo vivo, timeout e bloqueio de catálogo. Aceitar avô como pai
sem corrigir o lançamento deixaria o supervisor monitorando/matando o
redirecionador, em vez do worker efetivo; não é uma correção equivalente.
Executar apenas o Python base sem preservar a `.venv` também é insuficiente.
Não é necessário mudar `lab_supervisor.py`, credenciais ou os sinalizadores.

## Investigação mínima segura

O primeiro passo é o teste offline abaixo, não outro ensaio conectado:

```powershell
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_lab_supervision.py -k real_supervisor_challenge_over_pipe_without_database_imports
```

Esse teste inicia apenas um helper de desafio, com ambiente sintético. Não
inicia `lab_catalog.py`, não herda as credenciais reais e não importa o backend
de banco. Compara o lançamento atual e a correção candidata; verifica PID/PPID,
aceite do desafio, preservação de `sys.prefix` e disponibilidade de pytest na
`.venv`. Não imprime desafio, stdin, usuário, senha ou string de conexão.

Se for necessária instrumentação posterior do executor, usar motivos fixos em
lista permitida: por exemplo `A_CHALLENGE_PARENT`, `A_CHALLENGE_FORMAT`,
`A_CHALLENGE_INPUT`, `A_CONFIG`, `A_AUTH`, `A_DESTINATION`, `A_AUTH_FORMAT`,
`A_MODE`, `A_SUPERVISION`, `A_INTERNAL`. Separar no worker a aceitação do desafio,
a carga da configuração e o diagnóstico, sem imprimir `str(exception)`, repr,
traceback ou valores do ambiente. Para configuração, expor somente booleanos de
presença/validade/comparação; para processos, PID/PPID e comparações booleanas.

Essa instrumentação requer revisão coordenada de `_safe_result` e do formato de
saída: o protocolo atual rejeita chaves extras e etapas desconhecidas. Não basta
imprimir texto adicional no stdout do worker, pois isso causaria P FALHA. Não
exibir stderr bruto nem relaxar o parser. Nenhuma instrumentação ou nova
execução conectada foi feita nesta tarefa.

## Testes e escopo das mudanças

Foram adicionados 19 casos offline a `tests/test_lab_supervision.py`:
reprodução de A FALHA/P OK com saída global 1; quatro rejeições iniciais do
worker antes da construção da string; sete ambientes de desafio inválidos;
cinco entradas inválidas; e duas variantes de IPC real sem backend.

Na primeira execução, o teste que exigia aceite pelo lançamento atual falhou
(145 casos passaram), revelando a divergência real de PID/PPID. O teste final
registra esse comportamento e valida a alternativa proposta, sem marcar a
falha como xfail e sem alterar o executor.

Validação final dirigida: 147 testes aprovados em supervisão, catálogo, guarda,
configuração e database, todos offline. Ruff check, Ruff format --check e
git diff --check foram executados sobre as mudanças. A primeira execução teve
aviso de permissão no cache do pytest; a validação final desabilita esse cache.

Somente este relatório e testes foram alterados. Nenhuma conexão ao SQL
Anywhere, SQL, produção, modificação de credenciais, commit ou push foi feita.
O watchdog e o cancelamento do worker conectado continuam dependendo de uma
homologação própria; estes testes não a substituem.
