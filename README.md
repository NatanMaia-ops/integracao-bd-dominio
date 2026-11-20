# Integração BD Domínio

## Instalação e execução local

Requer Python 3.12 e `uv`. No Windows (PowerShell) ou Linux, a partir da raiz
do projeto, execute `uv sync --locked` para instalar exatamente as versões do
`uv.lock`. Para conferir sem alterar o ambiente: `uv sync --locked --dry-run --offline`.
O comando genérico `integracao-bd-dominio` foi removido por ser provisório;
use as CLIs específicas abaixo. Nenhuma delas deve receber credenciais por
argumentos de linha de comando.

Para uma demonstração **local com dados fictícios**, defina `IBD_WEB_ENV=development`,
`IBD_WEB_DATA_MODE=demo`, `IBD_WEB_USER`, `IBD_WEB_PASSWORD` e um
`IBD_WEB_SESSION_SECRET` aleatório de pelo menos 32 caracteres no ambiente
local protegido. Inicie com:

```text
uv run uvicorn integracao_bd_dominio.web:get_app --factory --host 127.0.0.1 --port 8000
```

Abra `http://127.0.0.1:8000/login`. No Windows, se `uv run` estiver bloqueado,
use `.venv\Scripts\python.exe -m uvicorn` com os mesmos argumentos; no Linux,
use `.venv/bin/python -m uvicorn`. O modo demo não acessa SQL Anywhere. O login
é obrigatório, com cookie `ibd5_session`, CSRF e limite de tentativas. Não use
credenciais de operação na demonstração.

No **modo persistente**, defina explicitamente `IBD_WEB_DATA_MODE=persistent` e
`IBD_SQLITE_PATH` como caminho absoluto para um SQLite privado fora do
repositório. O painel não volta silenciosamente aos dados fictícios quando o
SQLite está ausente ou desatualizado. Após autenticar, os botões **Exportar PDF**
em `/vacations` e `/asos` usam os mesmos filtros das listas; as rotas PDF também
exigem login. Consulte [a operação diária](docs/operacao-diaria.md) antes de
preparar extração, importação, backup, retenção ou restauração.

| Ambiente | Comando | Condição |
| --- | --- | --- |
| Windows | `python -B -m integracao_bd_dominio.sender` | Exige origem e SFTP aprovados, conta de leitura e isolamento homologado. |
| Linux | `python -B -m integracao_bd_dominio.sync --inbox /caminho/inbox --database /caminho/panel.sqlite3` | Usa diretórios privados previamente autorizados. |
| Windows ou Linux | `python -B -m integracao_bd_dominio.snapshots ARQUIVO --database CAMINHO` | Importação manual de arquivo local validado. |
| Windows ou Linux | `python -B -m integracao_bd_dominio.maintenance backup\|prune\|restore ...` | Use os argumentos e cuidados da operação diária. |

**Bloqueios para dados reais:** a conta Domínio existente foi autorizada pelo
cliente, mas possui privilégios superiores à leitura; uma conta exclusiva de
SELECT ainda precisa ser validada. O isolamento `snapshot` não foi homologado
no SQL Anywhere do cliente. A situação funcional real não possui mapeamento
validado e o acesso de uma única credencial a todas as empresas ainda depende
de aprovação explícita. Contas, ACLs, SFTP, backup externo, restauração e
monitoramento ainda não foram testados na VPS. A homologação demo não resolve
esses bloqueios.

## Interface do painel

As telas de login, visão geral, férias e ASOs compartilham componentes Jinja,
ícones SVG e `static/app.css`. O menu lateral fica visível no desktop; em telas
menores, a navegação aparece abaixo do cabeçalho. Os alertas de sincronização,
estados vazios e etiquetas de situação aparecem nas páginas de relatórios.
O Bootstrap continua carregado por CDN; o CSS do projeto é servido localmente.
Para visualizar, configure as variáveis de login descritas abaixo e execute
`uv run uvicorn integracao_bd_dominio.web:get_app --factory --host 127.0.0.1 --port 8000`.

## Exportação PDF

Após entrar no painel, abra `/vacations` ou `/asos`, escolha os filtros e use
**Exportar PDF**. As rotas autenticadas `/vacations.pdf` e `/asos.pdf` aceitam os
mesmos parâmetros das páginas. O PDF é gerado em memória com ReportLab, sem
arquivo temporário, e traz modo de demonstração, geração, última sincronização
e aviso de desatualização. A situação de ASO vencido usa apenas funcionários
ativos ou afastados. Dias disponíveis ficam como "Não calculado" até validar
a regra funcional. Para renderizar acentos, o servidor precisa de Arial no
Windows ou DejaVu Sans/Liberation Sans no Linux.

## Regras funcionais ainda dependentes do Domínio

O contrato JSON v1 aceita `situacao_funcional` como `ativo`, `afastado`,
`desligado`, `desconhecida` ou `null` legado (lido como desconhecida). O extrator
continua gerando `desconhecida` por padrão. A opção
`extract_snapshot(connection, classify_employee=adaptador)` existe para um
adaptador validado posteriormente; ela rejeita qualquer retorno fora das quatro
situações e não contém mapeamento de códigos do Domínio. Antes de ativá-la,
confirmar na origem como distinguir ativos, afastados (inclusive
licença-maternidade e férias), desligados e inativos em cada cenário relevante.

O painel conta como ASO vencido somente o de funcionário `ativo` ou `afastado`.
Um vencimento passado com situação desconhecida aparece como **situação
funcional desconhecida** na lista e no PDF, com aviso no painel; não é contado
como vencido elegível. Portanto, o indicador do modo persistente permanecerá
incompleto enquanto a classificação real não for validada.

Férias exibem os valores originais `DIAS_DIREITO`, `DIAS_GOZADOS`, `DIAS_ABONO`
e `SITUACAO`. Dias gozados positivos não classificam usufruto parcial: o
relatório mostra **Usufruto não classificado**. Só uma programação explícita
fornecida pela fonte aparece no grupo **Programadas**. O saldo disponível
continua sem cálculo até validação da regra funcional.

O MVP usa uma credencial interna compartilhada e permite ao usuário autenticado
consultar todas as empresas. Essa é uma **hipótese operacional para testes**, não
uma autorização confirmada pelo cliente. Obter aprovação explícita desse modelo
antes de publicar dados reais; caso haja segregação por empresa, será necessário
implementar autorização por empresa antes do deploy.

## Preparação da sincronização diária

`integracao_bd_dominio.sync` expõe `send_snapshot(connection, transport,
output_directory)`, `SFTPTransport` e `import_inbox(inbox_directory, database)`.
O comando `python -B -m integracao_bd_dominio.sender` fornece a conexão
ao extrator somente após validar as configurações operacionais de origem,
permissão de leitura e isolamento. Não o execute antes da homologação desses
controles. Os diretórios locais devem existir, ser absolutos, privados e estar
fora do repositório. Chave SSH e `known_hosts` também ficam fora do repositório.

Na implantação futura, provisionar uma conta SFTP restrita ao diretório de
entrada na VPS, uma chave SSH dedicada e `known_hosts` com a chave do servidor
verificada fora de banda. Configurar host, usuário, porta, chave, `known_hosts`
e diretório remoto autorizado no processo Windows. `SFTPTransport` exige
`StrictHostKeyChecking=yes`, autenticação por chave, modo não interativo e
publica primeiro como `.part`; o receptor ignora arquivos parciais. Não passar
esses caminhos ou opções por requisições web.

**O sender remoto permanece bloqueado. Mantenha o agendamento diário do Windows desativado.**
A configuração TLS e os limites de tempo foram exercitados apenas offline.
O cancelamento efetivo e a limpeza da sessão ainda exigem homologação no laboratório SAP.
Preserve os artefatos do laboratório Host-Only A → B, já homologado, sem repetir seus ciclos.

Após liberação operacional, a tarefa futura do Windows usará
`python -B -m integracao_bd_dominio.sender` com uma conta de serviço de
leitura e diretório de saída privado. Na implantação futura, agendar na VPS `python -m
integracao_bd_dominio.sync --inbox /srv/ibd/sftp/inbox --database
/var/lib/ibd/panel.sqlite3` por timer local, após a janela de envio. O comando
da VPS pode ser executado manualmente com dados fictícios antes do agendamento.
As duas rotinas usam arquivos de trava exclusivos e status JSON sem dados de
funcionários. Se uma execução for interrompida e deixar uma trava, verificar
que o processo terminou antes de removê-la manualmente. Manter permissões do
diretório de entrada e do SQLite restritas às contas necessárias. O SQLite
continua com o último conjunto válido quando não chega arquivo novo ou a
importação falha.

### Limites e confiança dos snapshots

Os limites padrão são 16 MiB por JSON, 1.000 empresas, 5.000 funcionários,
20.000 períodos de férias, 5.000 ASOs, 512 caracteres por campo textual e
2.000 linhas por PDF. Eles dão margem aos volumes de referência do laboratório
(275 funcionários, 596 períodos e 4 ASOs), mas devem ser conferidos antes da
primeira carga autorizada. As variáveis `IBD_MAX_SNAPSHOT_BYTES`,
`IBD_MAX_COMPANIES`, `IBD_MAX_EMPLOYEES`, `IBD_MAX_VACATIONS`,
`IBD_MAX_CERTIFICATES`, `IBD_MAX_TEXT_CHARS` e `IBD_MAX_PDF_ROWS` permitem
ajustes dentro de tetos fixos definidos em `limits.py`. Um excedente é
rejeitado; PDFs acima do limite respondem HTTP 413, sem arquivo parcial.
O extrator usa leitura limitada do cursor e a importação verifica o tamanho
do arquivo antes de interpretar o JSON.

`IBD_MAX_FUTURE_SECONDS` controla a tolerância para relógio adiantado (padrão:
300 segundos, máximo: 3.600). Datas sem fuso e snapshots além da tolerância
são rejeitados. Caso um SQLite antigo já contenha um horário futuro, o painel
mostra "Divergência de relógio"; corrija a origem e revise o conjunto anterior
antes de qualquer intervenção manual no armazenamento. Uma nova carga válida,
gerada perto ou depois da importação anterior, pode substituí-lo com registro
em `import_audit`; arquivos históricos não são usados nessa recuperação.

O receptor aceita apenas um diretório absoluto fora do repositório. No Linux,
há dois modos:

- **Legado (padrão):** o inbox e seus arquivos pertencem ao UID definido em
  `IBD_INBOX_OWNER_UID` (padrão: UID do processo importador), sem acesso para
  "outros" e sem escrita para o grupo.
- **Identidades separadas:** habilitado somente quando `IBD_INBOX_SENDER_UID`
  (UID da conta SFTP) e `IBD_INBOX_SHARED_GID` (grupo dedicado da conta SFTP)
  são definidos juntos, o que também exige `IBD_RECEIVER_STATE_DIR`. O inbox
  pertence ao importador e ao grupo compartilhado, com modo `3770` ou `3730`
  (setgid + sticky, nenhum acesso para outros). Os arquivos pertencem ao UID
  SFTP e ao grupo compartilhado, são legíveis pelo grupo e não podem ter
  escrita de grupo, execução, bits especiais ou acesso de outros. O importador
  precisa pertencer ao grupo como grupo suplementar; o grupo não pode ser o
  primário do importador nem o `IBD_SQLITE_READ_GID` do painel.

Em ambos os modos, os arquivos precisam ser regulares, sem symlink e sem hard
link. São abertos com `O_NOFOLLOW`; dono, modo e tamanho são verificados no
descritor aberto. A leitura é rejeitada se o arquivo mudar durante a leitura,
e o JSON validado é exatamente o importado. Diretórios, FIFOs e outras entradas
não regulares não são movidos: aparecem em `inspection_required` no status para
inspeção manual, sem interromper a importação dos demais arquivos.

`IBD_RECEIVER_STATE_DIR` (opcional no modo legado) define um diretório privado
do importador (`0700`) para `.receiver.lock`, `receiver.status.json` e
`.quarantine`. Sem essa variável, esses controles continuam no inbox, como
antes; nenhuma localização muda implicitamente. O diretório precisa estar fora
do inbox e no **mesmo sistema de arquivos e ponto de montagem**, porque a
quarentena usa rename atômico. Se encontrar `.receiver.lock` do importador no
inbox, o receptor recusa a execução: conclua a migração com os timers parados.
Nunca execute o importador sob a conta SFTP.

No Windows, a biblioteca padrão não verifica ACLs: confirme-as manualmente antes
do uso operacional. O modo de identidades separadas exige POSIX. Confirme também
propriedade e permissões dos diretórios ancestrais, do SQLite e dos backups na
VPS real.

Cada JSON inválido é colocado em quarentena com nome distinto; o status local
registra apenas a quantidade rejeitada, sem conteúdo pessoal. Falha ao mover
um arquivo interrompe o lote e preserva o último conjunto válido. Locks com
PID do mesmo host são recuperados automaticamente apenas quando o sistema
confirma que o processo não existe. No Windows, locks órfãos exigem inspeção
manual; idade isolada nunca autoriza remoção. UUID e timestamp servem à
identidade e ordenação, não autenticam a origem. A confiança depende do
isolamento da conta SFTP, chave SSH, host key e diretório privado; esses
controles ainda precisam de verificação na VPS. Não há endpoint web de
importação nem assinatura criptográfica própria.

## Snapshots locais (contrato v1)

O extrator reutilizável recebe uma conexão de leitura já aberta:
`snapshot = extract_snapshot(conexao_simulada)` e
`arquivo = write_snapshot(snapshot, diretorio_absoluto_externo)`, importados de
`integracao_bd_dominio.extractor`. Os testes offline usam consultas simuladas;
os ensaios conectados opt-in estão descritos na seção de laboratório.
O extrator compara as quatro consultas com as contagens de suas tabelas de
origem; qualquer divergência ou falha impede a publicação. A CLI `sender`
abre conexão real somente com configuração explícita e verificações operacionais
marcadas como concluídas. O arquivo JSON é escrito primeiro em arquivo
temporário no mesmo diretório e depois publicado por substituição atômica.

O importador rejeita snapshots anteriores ao conjunto válido. Quando um novo
snapshot totalmente vazio substituiria dados existentes, exige `--allow-empty`
e `--reason` com justificativa, registrada em `import_audit`. Use essa autorização
apenas após verificar o esvaziamento; ela não é necessária para um primeiro
snapshot vazio em testes controlados. Proteja o diretório de saída por ACL e
nunca inclua nomes de pessoas na justificativa.

O JSON possui `snapshot_id` (UUID), `version` (1), `generated_at` (ISO 8601
com fuso) e quatro listas: `companies`, `employees`, `vacations` e
`certificates`. Todas as listas podem estar vazias. As identidades são,
respectivamente, `codi_emp`, `(codi_emp, i_empregados)`,
`(codi_emp, i_empregados, i_ferias_aquisitivos)` e
`(codi_emp, i_empregados, i_atestado_ocupacional)`. Os demais campos exigidos e
seus tipos estão definidos em `snapshots.py`; datas são strings ISO `AAAA-MM-DD`
ou `null` nos campos opcionais. `situacao_funcional` aceita as quatro situações
descritas acima e `null` legado. O extrator mantém `desconhecida` enquanto não
houver adaptador validado. Nenhum vencimento de ASO é inferido.

Coloque o JSON sintético e o SQLite fora do repositório. Exemplo de importação:
`uv run python -m integracao_bd_dominio.snapshots C:\dados-ibd\exemplo.snapshot.json
--database C:\dados-ibd\painel.sqlite3`. O diretório deve existir e ter acesso
restrito à conta que executa a aplicação. A importação é atômica e repetida por
`snapshot_id` sem duplicação. Nunca execute o comando com um arquivo real nesta
etapa de desenvolvimento.

Para ler o SQLite no painel, configure `IBD_WEB_DATA_MODE=persistent` e
`IBD_SQLITE_PATH` com o caminho absoluto do arquivo fora do projeto. Sem
importação, o painel mostra "Ainda não importado"; após 48 horas da geração
do snapshot, mostra "Dados desatualizados". O modo padrão continua `demo`.

## Painel web de demonstração

Para homologação via domínio HTTPS no Easypanel, consulte o
[Dockerfile e guia de configuração](docs/homologacao-easypanel.md).
A imagem usa `production` com dados `demo`, preservando as restrições de HTTPS.

Defina `IBD_WEB_USER`, `IBD_WEB_PASSWORD` e `IBD_WEB_SESSION_SECRET` no ambiente
local. A chave de sessão deve ter pelo menos 32 caracteres aleatórios. Não
salve esses valores no repositório. Execute `uv run uvicorn
integracao_bd_dominio.web:get_app --factory --host 127.0.0.1 --port 8000`
e abra `http://127.0.0.1:8000/login`. O servidor fica restrito ao computador
local. O painel usa somente dados fictícios e não acessa o banco. A indicação
de última sincronização permanece como "Nunca" nesta demonstração.

`IBD_WEB_ENV=development` é o padrão e só aceita requisições HTTP locais: o
endereço do cliente e o Host precisam ser loopback/localhost. Não configure
proxy de cabeçalhos encaminhados no desenvolvimento. Para testar localmente,
use credenciais sintéticas no ambiente e não exponha a porta do Uvicorn.

Para a implantação HTTPS, configure `IBD_WEB_ENV=production` explicitamente.
Nesse modo, a aplicação recusa requisições cujo esquema ASGI não seja HTTPS,
marca o cookie como Secure, HttpOnly e SameSite=Strict e emite HSTS somente nas
respostas HTTPS. Gere `IBD_WEB_SESSION_SECRET` com pelo menos 32 bytes
aleatórios (por exemplo, `python -c "import secrets; print(secrets.token_urlsafe(48))"`)
e mantenha-o fora do repositório. `IBD_WEB_SESSION_MAX_AGE_SECONDS` define a
validade do cookie; o padrão é 28800 (8 horas) e são aceitos 60 a 86400
segundos. A sessão é um cookie assinado: sair limpa o cookie do navegador, mas
uma cópia roubada não pode ser revogada individualmente. Em incidente, troque
o segredo para invalidar todas as sessões.

Na VPS, termine TLS no proxy, redirecione HTTP para HTTPS, limite o acesso à
porta do Uvicorn ao proxy e repasse o esquema HTTPS. Configure o Uvicorn para
confiar nos cabeçalhos encaminhados **somente** do IP ou socket desse proxy
(por exemplo, `--proxy-headers --forwarded-allow-ips=127.0.0.1` quando o proxy
estiver no loopback). O proxy deve remover cabeçalhos `X-Forwarded-*` enviados
pelo cliente e gerar os seus próprios. A aplicação usa `request.client.host`
para limitar o login a cinco falhas por origem em 15 minutos, sem confiar
diretamente em `X-Forwarded-For`. Esse contador é por processo, reinicia com o
servidor e não cobre vários workers; aplique também um limite no proxy para
que a proteção seja consistente entre processos. Após o prazo, o acesso é
liberado automaticamente. Confirme a origem registrada pelo ASGI em uma
homologação isolada antes de abrir o acesso.

O peer confiável também precisa normalizar os cabeçalhos com base no transporte
real. Com `forwardedHeaders.insecure=true` no Traefik, confiar somente no seu
IP não autentica o HTTPS externo; um endpoint compartilhado do Swarm amplia
essa ambiguidade. Não liberar dados reais antes dos critérios do
[parecer de segurança do proxy](docs/seguranca-proxy-https.md).

As páginas e PDFs autenticados enviam `Cache-Control: no-store`, `nosniff`,
`Referrer-Policy: same-origin` e uma CSP que permite o CSS local e o Bootstrap
do CDN, sem scripts. Essa política mantém a origem nos POSTs de formulário
feitos pelo próprio painel, sem enviar Referer a outros sites. Os formulários
de saída usam POST e token CSRF da sessão.

As páginas `/`, `/vacations` e `/asos` exigem login. Férias aceitam filtros por
empresa e situação; ASOs por empresa, tipo, situação e intervalo de vencimento.
Datas de ASO ausentes são exibidas como informação ausente. A apresentação usa
Bootstrap por CDN, portanto o estilo completo requer acesso ao CDN.

## Evidências e limites da homologação

O estado de trabalho posterior ao commit `624fc0a` foi validado na M3.3-B:

| Ambiente | pytest offline | Ruff check / format |
| --- | --- | --- |
| Windows, Python 3.12.14 | 243 aprovados, 5 ignorados | Aprovados |
| Ubuntu 24.04.5 WSL2, Python 3.12.3 | 248 aprovados, nenhum ignorado | Aprovados |

Os ignorados Windows dependem de permissões POSIX, UID ou suporte a symlinks.
No Linux foi utilizada uma cópia privada dos 66 arquivos versionáveis atuais,
conferida por SHA-256, com ambiente virtual novo e `uv sync --locked`.
A primeira coleta falhou por ausência de `libodbc.so.2`, dependência nativa de
pyodbc. Após disponibilizar `libodbc2` e `libltdl7` oficiais do Ubuntu em
diretório temporário privado via `LD_LIBRARY_PATH`, a suíte completa passou;
nenhum pacote de sistema ou teste foi alterado para contornar a falha.
`uv` não instala essas bibliotecas nativas. Isso não instala o driver SAP nem
comprova conectividade SQL Anywhere no Linux.

Para reproduzir em um ambiente Linux que já disponibilize essas bibliotecas:

```text
uv sync --locked
uv run --locked pytest -q -p no:cacheprovider
uv run --locked ruff check .
uv run --locked ruff format --check .
```

O `git diff --check` passou no repositório Windows. A execução emite aviso de
depreciação do TestClient; o uv Linux também avisou sobre a diferença entre sua
versão e o intervalo do backend de build, sem impedir instalação ou testes.
O lockfile foi preservado. Nenhum ensaio conectado foi executado na M3.3-B.

Os resultados conectados já relatados para a cópia local são 131 empresas
cadastradas, 37 representadas nos registros, 275 funcionários, 596 períodos
de férias e 4 ASOs, sem duplicidades ou referências empresariais inválidas.
Essas contagens são evidências dessa cópia, não limites nem regras de produção.
O teste de consultas não executa a extração completa sob SNAPSHOT nem publica
JSON. A restauração do backup Domínio foi validada funcionalmente por
inicialização independente, caminho físico e contagens; isso não comprova
validação estrutural completa de tabelas, índices e chaves.

O diagnóstico relatado encontrou `SnapshotIsolationState = OFF`. O sender
solicita SNAPSHOT apenas na conexão ODBC; não habilita o recurso no banco,
não altera opções persistentes e não usa outro isolamento como fallback.
A extração operacional permanece bloqueada até comprovar o isolamento efetivo.
A conta operacional somente de leitura e o responsável autorizado pela validação
estrutural ainda precisam ser definidos; a ausência de `VALIDATE ANY OBJECT`
na conta consultada não equivale a ausência de permissão de SELECT.

Permanecem pendentes a extração real completa consistente, o mapeamento da
situação funcional, a aprovação do acesso a todas as empresas e a homologação
de permissões, SFTP, agendamentos, monitoramento e recuperação na VPS.
Os testes offline comprovam o fluxo sintético JSON v1 → SQLite → painel e a
preservação do conjunto anterior em falhas, sem comprovar esses controles reais.

## Validação controlada no laboratório

O teste separado `tests/lab_integration.py` não é descoberto pelo pytest comum.
Ele consulta apenas a instância local `IBD_M32_LAB`, banco `contabil_atual`,
por SharedMemory (sem `IBD_DB_HOST`). Confirme com o responsável pelo banco
o escopo da conta antes de ativá-lo e registre a autorização fora do repositório.
A conta EXTERNO do laboratório está autorizada, mas possui privilégios acima de
SELECT; o teste não a considera uma conta de privilégio mínimo. O sinalizador
abaixo confirma somente a autorização da execução local e não verifica privilégios.
A guarda exige confirmação explícita do caminho físico revisado. Na sessão
aberta, confere servidor, banco e arquivo antes da primeira consulta a dados.
O operador deve confirmar a identidade da cópia e o protocolo efetivo antes do ensaio.

Defina no ambiente local, sem salvar valores em arquivos do projeto:

- `IBD_DB_SERVER=IBD_M32_LAB`
- `IBD_DB_NAME=contabil_atual`
- `IBD_DB_DRIVER` com o nome do driver ODBC instalado
- `IBD_DB_HOST` ausente; remova a variável da sessão
- `SQLCONNECT` ausente; o conector rejeita essa variável no perfil local e remoto
- `IBD_DB_USER` e `IBD_DB_PASSWORD` da conta autorizada para o laboratório
- `IBD_LAB_AUTHORIZED=yes`, somente após aprovação da execução local
- `IBD_LAB_EXPECTED_DB_FILE` com o caminho absoluto da cópia aprovado para
  `tests/lab_integration.py`. Ele deve coincidir com a referência revisada no teste.
- `IBD_LAB_RUN=yes` para ativar o teste

Execute `python -B -m pytest -p no:cacheprovider -s tests/lab_integration.py`
com o interpretador do ambiente virtual. O resultado mostra apenas contagens,
quantidade de identificadores duplicados e o estado de cada validação. O teste
compara a quantidade de linhas retornadas com `COUNT(*)` das tabelas de origem,
detectando perdas causadas pelos JOINs. As referências 131, 275, 596 e 4 são
exibidas quando diferirem; diferenças em relação às referências não substituem
a comparação com as contagens atuais da cópia.

O ensaio isolado de SNAPSHOT está em `tests/lab_snapshot.py` e também não é
descoberto pelo pytest comum. Com o mesmo destino local, arquivo físico
revisado e autorização acima, defina `IBD_LAB_SNAPSHOT_RUN=yes` e execute
`python -B -m pytest -p no:cacheprovider -s tests/lab_snapshot.py`. Em conexão
nova, ele confere servidor, banco, arquivo físico e disponibilidade `ON`,
e encerra a leitura preliminar com rollback antes de aplicar o atributo ODBC.
Depois, confere o isolamento antes e após o `SELECT 1`, faz rollback e fecha
a conexão. Imprime apenas `validacao_snapshot: OK` em caso de sucesso.
Não altera `allow_snapshot_isolation` nem consulta registros pessoais.

Se esse ensaio falhar, `tests/lab_snapshot_diagnostic.py` separa as etapas sem
imprimir erros ODBC. Com o mesmo destino local e autorização, defina
`IBD_LAB_SNAPSHOT_DIAGNOSTIC_RUN=yes` e execute
`python -B -m pytest -p no:cacheprovider -s tests/lab_snapshot_diagnostic.py`.
Ele confirma a identidade e consulta `DB_PROPERTY('SnapshotIsolationState')`
na mesma conexão que usará para testar o atributo ODBC. Somente o estado
`ON`, com rollback preliminar bem-sucedido, permite testar o atributo.
A saída contém o estado categorizado e os códigos das etapas. O comando
não altera a opção do banco. O [protocolo AUD-09](docs/aud-09-homologacao-snapshot.md)
descreve o futuro ensaio de consistência sob concorrência.
