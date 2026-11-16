# IBD-5 — M3.4-B23-D: inicialização do worker Windows

## Comportamento corrigido

`tests/lab_catalog.py` seleciona agora o executável do worker antes de Popen.
No Windows, exige `sys._base_executable` como caminho absoluto para um arquivo
existente. Quando ele difere de `sys.executable`, lança o executável base e
define `__PYVENV_LAUNCHER__=sys.executable` somente no ambiente copiado do filho.
É a estratégia usada pelo `multiprocessing.popen_spawn_win32` do CPython local.
Em Python base sem `.venv`, remove eventual valor herdado dessa variável da
cópia do ambiente. O ambiente do supervisor e as credenciais não são alterados.

Isso evita que o handle/PID de Popen pertença ao redirecionador da `.venv`,
enquanto o código do worker roda em outro processo. A descrição e a reprodução
do comportamento anterior estão no [diagnóstico B23-C](diagnostico-probe-b23-c.md).

Executável base ausente, vazio, relativo, inexistente ou apontando para diretório
gera P FALHA antes de criar processo. Falhas de Popen também reprovam, sem
repetição e sem divulgar mensagens brutas. Não existe tentativa alternativa pelo
launcher. Fora do Windows, a seleção de executável continua usando
`sys.executable`; a observação nativa de PPID continua indisponível e reprova o
probe, como antes.

## Identidade e guardas preservadas

- O desafio continua aleatório, enviado por ambiente e stdin; não vai na linha
  de comando nem na saída.
- Antes de liberar stdin, o supervisor continua consultando o PPID do PID de
  Popen pelo snapshot nativo e verificando que o processo ainda está ativo.
- O worker continua exigindo que `os.getppid()` corresponda ao pai declarado.
  Não há aceitação de avô nem exceção para contornar divergências.
- RUN, AUTHORIZED, destino local exato, Host ausente, formato de autenticação,
  modo probe e bloqueio do catálogo real permanecem inalterados.
- Watchdog, parser estrito, coerência do código de saída e tratamento de
  encerramento permanecem inalterados. P OK continua significando coerência da
  supervisão/protocolo, inclusive quando o worker comunica uma falha controlada.

## Evidência offline

O helper real de regressão não executa `lab_catalog.py` nem importa o backend
de banco. Recebe um ambiente sintético e importa apenas o supervisor, a classe
de configuração, pytest e biblioteca padrão. Nenhuma conexão ou SQL é executado.

Foram verificadas três variantes por pipes reais:

| Lançamento | Resultado verificado no Windows com `.venv` |
| --- | --- |
| Antigo, por `sys.executable` | PID Python diferente do PID de Popen; pai do Python é o PID de Popen; desafio rejeitado. |
| Corrigido, usando `_worker_python` do executor | PID Python igual ao PID de Popen; pai Python igual ao supervisor; desafio aceito; código 0. |
| Corrigido, com PID de pai declarado adulterado | Mesma relação real direta, mas desafio rejeitado e código 1. |

Nas três variantes, `sys.prefix` foi preservado, pytest foi efetivamente
importado do prefixo esperado e `DatabaseConfig.from_env()` recuperou exatamente
a configuração sintética, incluindo Host ausente. Os resultados são booleanos;
nenhum valor de credencial ou desafio é impresso.

Os testes também cobrem a integração da seleção com os argumentos de Popen,
preservação das configurações e do desafio na cópia do ambiente, não alteração
do ambiente original, seis variantes de base indisponível, Python fora de venv,
ausência do atributo fora do Windows, erros de criação e falha de startup sem
JSON. Os testes anteriores de PID divergente, filho já encerrado, observação
indisponível e watchdog continuam ativos.

## Validação

Suíte completa: **585 aprovados, 5 ignorados**, com um aviso de depreciação
Starlette/httpx já existente. Comando usado com o Python 3.12.14 da `.venv`:

```powershell
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp <diretorio-temporario-exclusivo-fora-do-repositorio>
```

O diretório é criado com nome exclusivo `ibd-b23-d-<GUID>` sob o diretório
temporário do usuário; não é reutilizado em nova execução. O cache do pytest é
desabilitado para evitar o problema de permissão já observado no repositório.
Ruff check e Ruff format --check foram executados para o repositório completo;
git diff --check também aprovado. O formatador exigiu ajustar o exemplo Python
do relatório B23-C, sem mudança de seu significado.

## Limites remanescentes

`sys._base_executable` e `__PYVENV_LAUNCHER__` são detalhes do CPython: trocar o
runtime ou a distribuição requer revalidar o teste real de IPC. A validação do
arquivo base não elimina corrida entre checagem e criação; erro de criação
reprova sem fallback. Os testes com Popen simulado cobrem falhas de lançamento;
o subprocesso real confirma o arranjo de processos e a `.venv` desta instalação.

A conferência nativa permanece um snapshot, com a janela de corrida já descrita
na documentação do catálogo. Quem controla ambiente/processo não é autenticado
por esse desafio. Homologação do driver, conexão, SQL e cancelamento conectado
não é demonstrada por estes testes. `lab_timeout.py` não foi alterado nesta
correção específica do worker de catálogo.

Nenhum servidor foi iniciado ou encerrado, nenhum probe conectado foi executado,
nenhuma credencial foi modificada e não houve commit ou push.
