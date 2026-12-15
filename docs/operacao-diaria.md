# IBD-5: preparação da operação diária

**O sender remoto permanece bloqueado. Mantenha o agendamento diário do Windows desativado.**
Os controles TLS e de timeout foram exercitados somente offline. O cancelamento
real e a limpeza da sessão ainda dependem do laboratório SAP. A extração
completa sob SNAPSHOT também depende de homologação. O diagnóstico relatado
para a cópia local encontrou `SnapshotIsolationState = OFF` no ensaio registrado.
O estado atual depende de nova verificação autorizada.
O laboratório Host-Only A → B já foi homologado e seus ciclos devem permanecer
congelados. Nunca coloque senha, chave SSH ou snapshot no repositório, na
linha de comando ou no log.

## Preparação do ambiente

Instale Python 3.12 e `uv`. Use `uv sync --locked` na raiz do projeto; na VPS,
`uv sync --locked --no-dev` é suficiente para executar o serviço. Em uma
verificação sem instalação, use `uv sync --locked --dry-run --offline`. Confirme
que o driver ODBC do SQL Anywhere está instalado no Windows que fará a
extração. Para executar a suíte offline Linux atual, pyodbc também precisa do
runtime nativo unixODBC (`libodbc.so.2` e `libltdl.so.7`, disponibilizados pelos
pacotes Ubuntu `libodbc2` e `libltdl7`); `uv sync` não fornece essas bibliotecas.
Isso não exige o driver SAP nem conexão com banco nos testes offline.
O pacote não possui entrypoint genérico: execute os módulos indicados
abaixo com o Python da `.venv`.

O painel demo usa `IBD_WEB_ENV=development`, `IBD_WEB_DATA_MODE=demo`,
`IBD_WEB_USER`, `IBD_WEB_PASSWORD` e `IBD_WEB_SESSION_SECRET` sintéticos e
locais. Inicie com `python -m uvicorn integracao_bd_dominio.web:get_app --factory
--host 127.0.0.1 --port 8000`. Para o painel persistente, configure
`IBD_WEB_DATA_MODE=persistent`, `IBD_SQLITE_PATH` absoluto e as variáveis de
autenticação; em produção, também `IBD_WEB_ENV=production` e HTTPS na borda.
Login, relatórios e PDFs requerem autenticação. Em férias e ASOs, **Exportar PDF**
mantém os filtros visíveis. Não faça fallback para demo em caso de falha do SQLite.

## Fluxo e comandos

1. Após liberação operacional, o fluxo previsto no Windows usa `python -B -m integracao_bd_dominio.sender` para confirmar isolamento `snapshot`, extrair e validar o JSON v1, fechar a conexão e publicar por SFTP. O sender não habilita SNAPSHOT no banco. Na versão atual, a barreira interrompe a execução antes de ODBC e de qualquer envio ou reenvio.
2. Na VPS, `python -B -m integracao_bd_dominio.sync --inbox /srv/ibd/sftp/inbox --database /var/lib/ibd/panel.sqlite3` importa arquivos publicados. A importação é transacional; arquivos inválidos seguem para quarentena. O painel lê a última importação válida. A configuração de identidades separadas está em [Permissões da recepção SFTP](#permissões-da-recepção-sftp).
3. `python -B -m integracao_bd_dominio.maintenance backup --database /var/lib/ibd/panel.sqlite3 --backup-dir /var/backups/ibd` cria um backup SQLite consistente e validado.
4. `python -B -m integracao_bd_dominio.maintenance prune --inbox /srv/ibd/sftp/inbox --database /var/lib/ibd/panel.sqlite3 --backup-dir /var/backups/ibd` aplica a retenção. No Windows, use também `--sender-dir` com os caminhos apropriados para reter arquivos locais.

Use o interpretador da `.venv` e caminhos absolutos. Nunca passe credenciais em argumentos. Os diretórios precisam existir antes da execução, fora do repositório. O sender registra apenas status, horário e UUID em `sender.status.json`; o importador faz o mesmo em `receiver.status.json` (no diretório de controle; inclui `rejected_files` e `inspection_required`). Configure monitoramento para status de falha, ausência de nova importação e idade dos dados no painel.

## Configuração do Windows

O [protocolo AUD-09](aud-09-homologacao-snapshot.md) descreve a futura
homologação de SNAPSHOT sob concorrência em cópia descartável sintética.
Os roteiros SNAPSHOT conferem a identidade efetiva e só aplicam o atributo
ODBC após confirmar `ON` e encerrar a leitura preliminar com rollback.

Configure variáveis no contexto da conta de serviço, em armazenamento protegido pelo sistema. Exemplo de **nomes** para desenvolvimento com mocks, sem valores operacionais:

```text
IBD_DB_SERVER, IBD_DB_NAME, IBD_DB_DRIVER, IBD_DB_HOST, IBD_DB_PORT
IBD_DB_USER, IBD_DB_PASSWORD
IBD_APPROVED_DB_SERVER, IBD_APPROVED_DB_NAME, IBD_APPROVED_DB_HOST
IBD_APPROVED_DB_DRIVER, IBD_APPROVED_DB_PORT
IBD_DB_READ_ONLY_VERIFIED, IBD_DB_SNAPSHOT_ISOLATION_VERIFIED
IBD_SNAPSHOT_OUTPUT_DIR
IBD_SFTP_HOST, IBD_SFTP_USER, IBD_SFTP_PORT
IBD_SFTP_KEY_FILE, IBD_SFTP_KNOWN_HOSTS, IBD_SFTP_REMOTE_DIRECTORY
IBD_APPROVED_SFTP_HOST, IBD_APPROVED_SFTP_USER, IBD_APPROVED_REMOTE_DIRECTORY
```

Exemplo de configuração **local de desenvolvimento**, deliberadamente bloqueada para conexão real:

```powershell
$env:IBD_DB_READ_ONLY_VERIFIED = 'no'
$env:IBD_DB_SNAPSHOT_ISOLATION_VERIFIED = 'no'
$env:IBD_DB_SERVER = 'LAB_FICTICIO'
$env:IBD_DB_NAME = 'dados_sinteticos'
$env:IBD_DB_HOST = 'localhost'
$env:IBD_DB_PORT = '2638'
$env:IBD_SFTP_HOST = 'example.invalid'
$env:IBD_SFTP_REMOTE_DIRECTORY = '/private/inbox'
```

Exemplo de **inventário de produção** para preenchimento no cofre/gerenciador de configuração, nunca em arquivo versionado:

```text
Origem aprovada: IBD_APPROVED_DB_SERVER / IBD_APPROVED_DB_NAME / IBD_APPROVED_DB_HOST / IBD_APPROVED_DB_DRIVER / IBD_APPROVED_DB_PORT
Conta de leitura: IBD_DB_USER / IBD_DB_PASSWORD (segredo protegido)
Destino aprovado: IBD_APPROVED_SFTP_HOST / IBD_APPROVED_SFTP_USER / IBD_APPROVED_REMOTE_DIRECTORY
Identidade SSH: IBD_SFTP_KEY_FILE / IBD_SFTP_KNOWN_HOSTS (arquivos protegidos)
Verificações pendentes: IBD_DB_READ_ONLY_VERIFIED / IBD_DB_SNAPSHOT_ISOLATION_VERIFIED
```

Para produção, preencha os valores aprovados fora do projeto. Os campos `IBD_APPROVED_*` devem coincidir exatamente com origem e destino configurados. Defina as duas verificações `IBD_DB_*_VERIFIED=yes` **somente** depois de comprovar em laboratório a conta exclusiva de leitura e o suporte ao isolamento. São declarações operacionais, não uma verificação automática do banco. A chave privada e `known_hosts` devem ser arquivos separados, fora do projeto, com ACL restrita. Cadastre a host key por canal confiável e compare a impressão digital; o transporte exige `StrictHostKeyChecking=yes`. Verifique ACL do diretório de saída e da conta que executa a tarefa.

Para o Task Scheduler, a configuração futura usa a ação `C:\caminho\projeto\.venv\Scripts\python.exe`, argumentos `-B -m integracao_bd_dominio.sender` e pasta inicial do projeto. Após a liberação, use conta dedicada, sem sessão interativa, e configure **não iniciar uma nova instância** se a anterior estiver em execução. Programe após a janela de atualização do Domínio. O lock no diretório de saída também rejeita concorrência. Nesse fluxo, um envio interrompido é tentado novamente com o mesmo arquivo validado. Uma falha anterior à geração exige nova extração. Uma reexecução depois de envio bem-sucedido no mesmo dia UTC não duplica o envio.

### Perfil remoto protegido na D77-A

O perfil remoto valida servidor, banco, driver, host e porta antes da execução.
O host aceita um nome DNS ASCII sem ponto final ou um endereço IPv4 canônico.
O perfil preserva TCP/IP direto, sem descoberta por broadcast, com verificação
do nome lógico do servidor e `ASTART=NO`. A política requer correspondência
exata de host, porta, servidor, banco e driver com a autorização protegida
em `odbc_policy.APPROVED_REMOTE_POLICY`. O projeto distribui essa política
ausente. A implantação futura precisa proteger o código, a origem da política,
a âncora e seus ancestrais contra alteração pela conta do executor. As variáveis
`IBD_APPROVED_DB_*` continuam sendo conferências auxiliares. A preparação ODBC
comum rejeita `SQLCONNECT` em ambos os perfis. O perfil remoto também rejeita
tentativas de sobrescrever parâmetros TLS por variáveis de ambiente.

A preparação usa `ENC=TLS`, uma âncora PEM pública aprovada por SHA-256,
`CERTIFICATE_NAME` para conferir o Common Name explícito e
`MIN_TLS_VERSION=1.2`. Esse controle de CN é específico do SQL Anywhere.
Confirmar em laboratório a validação de cadeia e nome, a rejeição de
certificados não confiáveis ou expirados, a sintaxe do caminho da âncora e
os valores reportados pela DLL. [TLS no SQL Anywhere 17](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/3bcc49dd6c5f1014b1c7cf1e680ab566.html)

Os limites da política são inteiros positivos em segundos. Login ODBC,
`TO` do TCP e `AppConnTimeout` têm teto individual de 60 segundos. A soma de
`TO` e `AppConnTimeout` precisa caber no orçamento configurado de login.
Essa relação é uma regra local de configuração e o tempo efetivo precisa ser
medido. Para consultas, a verificação de sessão exercitada por mocks exige o valor efetivo de `request_timeout`
igual ao aprovado, entre 1 e 300 segundos. A opção depende de provisionamento
autorizado pelo DBA. O código preparado consulta propriedades da sessão e
exige rollback e fechamento, sem executar `SET` ou cancelar processos.
[AppConnTimeout](https://help.sap.com/docs/PRODUCT_ID/61ecb3d4d8be4baaa07cc4db0ddb5d0a/9153575f852c4c558189e813dcc3e0c9.html?version=17.0.01) · [Expiração de request_timeout](https://help.sap.com/docs/SAP_SQL_Anywhere/8534f27c56354283bd00fc8f77adaf94/80c445eb6ce21014adc0b9d88afa6400.html)

O sender permanece bloqueado antes de abrir ODBC, extrair ou reenviar
snapshots, inclusive quando uma política completa é fornecida em teste. A
homologação conectada futura exige provar os limites de abertura, cancelamento
efetivo durante execução e leitura de resultados, rollback, fechamento e
encerramento da sessão no servidor. Confirmar também a vinculação do driver
registrado à DLL aprovada e o comportamento do pooling sob a identidade
operacional.

As ferramentas locais continuam sujeitas às próprias guardas de laboratório.
A string local explicita `LINKS=SharedMemory` e `ASTART=NO`. A serialização
preserva Unicode e espaços internos de credenciais. Ela rejeita ponto e
vírgula, chaves, aspas, controles e espaços externos de forma conservadora.
O comportamento de escape desses valores na DLL SAP ainda exige ensaio
dedicado. A validação simulada cobre a string produzida e a rejeição antes
da chamada ao driver.

## Isolamento das leituras

O teste offline usa conexões e transportes simulados. Os ensaios conectados
`tests/lab_integration.py`, `tests/lab_snapshot.py` e
`tests/lab_snapshot_diagnostic.py` são opt-in e não são coletados pelo pytest
comum. Consulte as condições de execução e evidências no README; aprovação
offline não autoriza marcar os sinalizadores operacionais como verificados.

A extração usa uma conexão nova com autocommit desativado. Configura SNAPSHOT pelo atributo específico `SA_SQL_ATTR_TXN_ISOLATION` (1908) e pelo valor `SA_SQL_TXN_SNAPSHOT` (32), definidos no `saodbc.h` do SDK SQL Anywhere 17. Consulta `CONNECTION_PROPERTY('isolation_level')` após a configuração, antes da leitura e após as consultas. Uma resposta diferente de `snapshot` interrompe a extração. O fluxo exige `rollback` e fechamento antes do SFTP. O código não executa transação de escrita nem habilita `allow_snapshot_isolation`. A consistência sob concorrência e a limpeza real da sessão ainda exigem validação em laboratório isolado. **AUD-09 continua pendente de teste real controlado.** Configure `IBD_DB_SNAPSHOT_ISOLATION_VERIFIED=yes` somente após essa comprovação.

## VPS: agendamento proposto

Exemplo para revisão da equipe de infraestrutura (não instalar automaticamente):

```ini
# /etc/systemd/system/ibd-import.service
[Unit]
Description=Importacao local de snapshots IBD-5
[Service]
Type=oneshot
User=ibd-import
Group=ibd-import
UMask=0077
WorkingDirectory=/opt/ibd/app
Environment=IBD_INBOX_SENDER_UID=10003 IBD_INBOX_SHARED_GID=10003
Environment=IBD_RECEIVER_STATE_DIR=/srv/ibd/receiver IBD_SQLITE_READ_GID=10001
ExecStart=/opt/ibd/app/.venv/bin/python -B -m integracao_bd_dominio.sync --inbox /srv/ibd/sftp/inbox --database /var/lib/ibd/panel.sqlite3
NoNewPrivileges=true
ProtectSystem=strict
# Um único caminho para inbox e controle: a quarentena usa rename e falha
# (com segurança) entre bind mounts distintos.
ReadWritePaths=/srv/ibd /var/lib/ibd

# /etc/systemd/system/ibd-import.timer
[Unit]
Description=Importacao diaria IBD-5
[Timer]
OnCalendar=*-*-* 04:00:00
Persistent=true
RandomizedDelaySec=5m
[Install]
WantedBy=timers.target
```

Defina fuso e janela de envio antes de ativar. Um timer separado, após a importação, executa `maintenance backup` e depois `maintenance prune`; não faça a retenção se o backup falhar. O serviço `oneshot` e os locks rejeitam concorrência. `Persistent=true` recupera uma execução perdida após reinício. Repetir a importação do mesmo UUID é idempotente. Monitore `receiver.status.json` e a data da última sincronização; atraso não deve provocar fallback para demonstração.

Exemplo de serviço de manutenção, a ser agendado por timer separado após a janela de importação:

```ini
[Unit]
Description=Backup e retencao IBD-5
[Service]
Type=oneshot
User=ibd-import
Group=ibd-import
UMask=0077
WorkingDirectory=/opt/ibd/app
Environment=IBD_INBOX_SENDER_UID=10003 IBD_INBOX_SHARED_GID=10003
Environment=IBD_RECEIVER_STATE_DIR=/srv/ibd/receiver
ExecStart=/opt/ibd/app/.venv/bin/python -B -m integracao_bd_dominio.maintenance backup --database /var/lib/ibd/panel.sqlite3 --backup-dir /var/backups/ibd
ExecStart=/opt/ibd/app/.venv/bin/python -B -m integracao_bd_dominio.maintenance prune --inbox /srv/ibd/sftp/inbox --database /var/lib/ibd/panel.sqlite3 --backup-dir /var/backups/ibd
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/srv/ibd /var/lib/ibd /var/backups/ibd
```

`systemd` executa os dois `ExecStart` na ordem em `Type=oneshot` e não executa a retenção se o backup falhar. Programe timer semelhante ao de importação, em horário posterior, sem sobreposição operacional.

## Retenção, backup e restauração

O receptor exige `incidents.sqlite3` (esquema v2) e `incidents.initialized` no diretório de controle (no próprio inbox apenas no modo legado privado). O marcador e o SQLite compartilham um UUID do histórico. O histórico registra horário UTC, motivo, estados e metadados de identidade da entrada, sem copiar o conteúdo do snapshot. Nomes fora do padrão são contabilizados sem persistir o nome recebido. A importação, as consultas de incidentes e a retenção não criam nem migram o histórico. Um par ausente, incompatível ou inseguro bloqueia a operação antes de mover ou excluir entradas. Monitore o código de saída do receptor, pois a falha na abertura do histórico preserva o status anterior.

### Provisionar e recuperar o histórico

Execute como a conta importadora, com a mesma configuração do receptor e da manutenção. Os quatro comandos administrativos de incidentes adquirem o lock do receptor. Os caminhos abaixo são exemplos para ambiente autorizado.

```bash
python -B -m integracao_bd_dominio.maintenance init-incidents --inbox /srv/ibd/sftp/inbox
python -B -m integracao_bd_dominio.maintenance adopt-incidents --inbox /srv/ibd/sftp/inbox --offline-confirmed
python -B -m integracao_bd_dominio.maintenance backup-incidents --inbox /srv/ibd/sftp/inbox --backup-dir /var/backups/ibd-incidents
python -B -m integracao_bd_dominio.maintenance restore-incidents --inbox /srv/ibd/sftp/inbox --backup-dir /var/backups/ibd-incidents --bundle "$IBD_INCIDENT_BUNDLE" --history-id "$IBD_INCIDENT_HISTORY_ID" --offline-confirmed --reconciled
```

- **Instalação nova:** use apenas `init-incidents`. Ele exige ausência de banco, auxiliares, marcador e vestígios como status ou quarentena. A operação confirma o banco e publica o marcador por último. Se houver vestígios de perda, interrompa e investigue. Um diretório vazio é condição técnica, não prova que nunca houve histórico.
- **Histórico legado:** suspenda as entregas, o receptor e a manutenção e preserve uma cópia privada do banco e dos auxiliares antes de usar `adopt-incidents --offline-confirmed`. A adoção valida a integridade, aceita os esquemas legados reconhecidos e preserva as linhas. O SQLite pode recuperar um journal legítimo. Para completar uma publicação interrompida em v2, use também `--resume-identity UUID` somente após comprovar a origem e a atualidade do banco e reconciliar as evidências. O UUID fornecido deve coincidir com o do banco. Não use essa opção para encobrir perda do histórico.
- **Backup independente:** mantenha um diretório privado já criado, separado do inbox e do controle. O comando gera um conjunto `incidents-<identificador>` com cópia consistente do SQLite e publica `manifest.json` por último. Guarde o conjunto completo e o UUID em armazenamento independente. A rotina de backup do painel não substitui esse backup. Um conjunto sem manifesto não é restaurável. A retenção dos conjuntos de incidentes é administrada separadamente.
- **Restauração:** preserve os artefatos atuais e suspenda entregas, receptor e manutenção. Valide procedência e atualidade e compare as intenções do backup com o inbox e a quarentena, incluindo o período posterior à cópia. Informe o nome do conjunto em `IBD_INCIDENT_BUNDLE` e o UUID previamente verificado em `IBD_INCIDENT_HISTORY_ID`. Informe `--reconciled` apenas após essa conferência. O comando valida manifesto, SHA-256, integridade, esquema e UUID. O banco de destino precisa estar ausente, sem auxiliares órfãos. O operador deve preservar qualquer banco ou auxiliar remanescente fora dos nomes ativos antes de restaurar. Um marcador existente só é aceito se válido e correspondente. Se o marcador estiver ausente, ele será publicado por último, com o UUID restaurado.

Sem backup confiável ou evidência suficiente de reconciliação, mantenha a retenção e a recepção suspensas. Um backup antigo pode ter o mesmo UUID. A ausência de journal é normal após um fechamento limpo e o par banco–marcador não detecta a remoção de um journal necessário. No Windows, confira as ACLs do controle, do backup e dos ancestrais no laboratório.

Antes de mover um arquivo rejeitado, o receptor confirma no histórico a intenção e o nome exato da quarentena. Na retomada, sob o lock do receptor, só repete a movimentação se a origem ainda corresponder à intenção e o destino estiver ausente. Só confirma uma movimentação quando a origem está ausente e o destino planejado tem a identidade esperada. Divergências ficam pendentes de inspeção e os caminhos associados ficam protegidos da importação ou retenção automática. Entradas não regulares detectadas antes da movimentação ficam no inbox. A confirmação de quarentena mantém a resolução do incidente pendente.

Para inspecionar pendências, use `list_pending_incidents()` no diretório de controle, com a identidade do importador e sem receptor ou manutenção em execução. Em caso de evidência ambígua, preserve os arquivos e examine a origem e o destino com o responsável pela operação. Ainda não há CLI de resolução nem política de expurgo do histórico.

O histórico usa rollback journal local e recusa WAL, links e auxiliares inseguros. Em POSIX, mantenha o banco em `0600` e os diretórios de controle e seus ancestrais protegidos contra substituição por outras identidades. Em Windows, audite as ACLs do controle e de seus ancestrais. As conferências no caminho não substituem esse isolamento. Uma troca exatamente entre a última conferência e o rename ainda pode mover outra entrada, mas o receptor não confirma a quarentena se a evidência divergir. As verificações usam metadados do sistema de arquivos e não impedem alterações por uma conta que já controle o estado privado.

A restauração funcional já relatada da cópia Domínio não substitui a validação
estrutural SQL Anywhere, ainda pendente de execução por responsável com o
privilégio necessário. Os comandos abaixo operam sobre o SQLite do painel;
não validam nem restauram o banco Domínio.

Padrões configuráveis: snapshots recebidos 30 dias (`IBD_RETENTION_SNAPSHOT_DAYS`), quarentena 14 dias (`IBD_RETENTION_QUARANTINE_DAYS`), backups 90 dias (`IBD_RETENTION_BACKUP_DAYS`), mínimo de 2 backups (`IBD_RETENTION_KEEP_BACKUPS`). Valores de 1 a 3650 são aceitos; mesmo se a configuração pedir 1, a retenção preserva pelo menos **dois backups comprovadamente íntegros**, quando existirem. Cada backup nomeado é verificado com `PRAGMA integrity_check`, conexão SQLite somente leitura e presença de um snapshot válido. Backups corrompidos não contam para o mínimo. Se houver apenas um íntegro, ele é preservado sem limite de idade; se nenhum for íntegro, nenhum backup é excluído. Falha inconclusiva de leitura ou verificação interrompe a retenção antes das exclusões. O comando também preserva o UUID atualmente importado e o arquivo de snapshot mais recente. Só remove arquivos com nomes próprios do projeto dentro dos diretórios autorizados, após adquirir locks. Status atual não é apagado; arquivamento ou rotação do diário do sistema fica a cargo da infraestrutura, sem dados pessoais. Backups devem ser copiados para armazenamento privado separado da VPS, com retenção e restauração testadas pela equipe operacional. **`integrity_check` não substitui um teste real de restauração**; execute restaurações periódicas em ambiente isolado e confirme os relatórios.

Restauração exige parada do painel, importador, timer e processos que possam abrir SQLite. Confirme os caminhos e execute:

```text
python -B -m integracao_bd_dominio.maintenance restore --backup-file /var/backups/ibd/panel-AAAA.sqlite3 --database /var/lib/ibd/panel.sqlite3 --backup-dir /var/backups/ibd --inbox /srv/ibd/sftp/inbox --offline-confirmed
```

Use o nome real gerado pelo comando de backup (o exemplo acima é ilustrativo). Execute com as mesmas variáveis `IBD_INBOX_*`, `IBD_RECEIVER_STATE_DIR` e `IBD_SQLITE_READ_GID` do importador: o lock do receptor fica no diretório de controle. A restauração valida o backup com `PRAGMA integrity_check`, cria cópia prévia do SQLite atual e faz substituição atômica. Se a cópia prévia falhar, não substitui o banco. Verifique o UUID, a última importação e as páginas do painel antes de reiniciar. Restaurar uma versão antiga pode exigir reimportar um snapshot mais recente ainda presente no inbox. Não use a restauração com serviço web ativo; o marcador `--offline-confirmed` é uma confirmação operacional, não detecta todos os leitores.

## Permissões e proveniência pendentes de verificação na VPS

- Conta SFTP dedicada: chave restrita, destino fixo, sem shell; grava apenas no inbox. Não execute o importador sob essa conta. A matriz e as verificações estão em [Permissões da recepção SFTP](#permissões-da-recepção-sftp).
- Conta importadora: lê o inbox via grupo compartilhado; escreve SQLite, controle (lock, status, quarentena) e backups. Os diretórios privados devem ser protegidos contra outras contas. Verifique a topologia de permissões com a conta real; o código faz verificações POSIX parciais, e ACLs Windows exigem inspeção externa.
- Conta web: acesso de leitura somente ao SQLite e seus diretórios; **sem acesso de escrita ao inbox, quarentena, backup, chave SSH ou `known_hosts`**. Teste a leitura SQLite nessa configuração antes do deploy, inclusive necessidade de arquivos auxiliares e permissões do diretório. A aplicação não possui endpoint de importação.
- SQLite no POSIX: sem `IBD_SQLITE_READ_GID`, o arquivo permanece `0600`. Para identidades separadas, configure **somente no importador e na CLI de restauração** `IBD_SQLITE_READ_GID=10001` após criar e validar esse grupo no sistema. A política exige GID decimal positivo existente, atribui o grupo ao arquivo e usa `0640`; a conta web precisa pertencer ao grupo e ter travessia do diretório, mas não permissão de escrita no arquivo ou diretório. O importador (UID previsto 10002) precisa conseguir alterar o grupo; falha de `chown`/`chmod` interrompe a operação sem liberar acesso adicional. No Windows, esta variável não altera permissões. Backups e cópias anteriores continuam `0600` em diretório privado, sem acesso web.
- A restauração ajusta a cópia temporária antes de `os.replace`, preservando o SQLite atual se a política falhar. Na importação, o commit ocorre antes do ajuste final: uma falha de permissão pode ser reportada **após** os novos dados terem sido confirmados. Nesse caso, não presuma rollback; mantenha o painel parado ou sem acesso, confira o UUID e as permissões e só então retome a operação. Um arquivo SQLite novo é criado inicialmente como `0600`. Homologue na VPS a leitura `mode=ro` pela identidade web, as permissões dos diretórios e a ausência de escrita via grupo.
- Confira dono, modo, ACL, montagem, backup fora da VPS, retenção dos backups externos, NTP, alertas e política de logs. UUID e horário não provam a origem; a proveniência depende da conta SFTP e isolamento verificados.

## Permissões da recepção SFTP

Matriz alvo (nada disto é criado automaticamente pelo projeto):

| Conta | UID | GID primário | Suplementares | Shell |
|---|---|---|---|---|
| `ibd-web` (painel) | 10001 | 10001 | — | nologin |
| `ibd-import` | 10002 | 10002 | 10001, 10003 | nologin |
| `ibd-sftp` | 10003 | 10003 | — | nologin |

| Caminho | Dono:grupo | Modo |
|---|---|---|
| `/srv`, `/srv/ibd`, `/srv/ibd/sftp` (chroot) | root:root | 0755 |
| `/srv/ibd/sftp/inbox` | ibd-import:ibd-sftp | 3770 (ou 3730) |
| arquivos recebidos | ibd-sftp:ibd-sftp | 0640 |
| `/srv/ibd/receiver` (controle) | ibd-import:ibd-import | 0700 |
| `/var/lib/ibd`, SQLite, `/var/backups/ibd` | política SQLite já homologada | sem alteração |

Variáveis do importador e da CLI de manutenção (os padrões preservam o modo legado):

| Variável | Padrão | Valor previsto |
|---|---|---|
| `IBD_INBOX_SENDER_UID` | ausente (modo legado) | `10003` |
| `IBD_INBOX_SHARED_GID` | ausente (modo legado) | `10003` |
| `IBD_RECEIVER_STATE_DIR` | ausente: controles no inbox | `/srv/ibd/receiver` |
| `IBD_INBOX_OWNER_UID` | UID do importador | não definir (ou igual ao importador) |

O receptor recusa:
- configuração parcial (UID sem GID, ou o contrário);
- modo compartilhado sem diretório de controle;
- UID SFTP igual ao do importador, ou inexistente;
- GID inexistente, igual ao primário do importador ou ao `IBD_SQLITE_READ_GID`, ou sem o importador como membro;
- inbox fora de `3770`/`3730`, ou com dono ou grupo diferentes;
- diretório de controle dentro do inbox, acessível ao grupo, ou em outro sistema de arquivos.

O sticky bit impede que a conta SFTP apague ou renomeie entradas do importador. Como o importador é dono do diretório, ele pode mover arquivos para a quarentena e aplicar a retenção. Controles falsos que a conta SFTP crie no inbox (`.receiver.lock`, `.quarantine`, `receiver.status.json`) são ignorados.

Bloco sshd sugerido para revisão (não aplicar sem homologação):

```text
Match User ibd-sftp
    ChrootDirectory /srv/ibd/sftp
    ForceCommand internal-sftp -u 0027 -d /inbox
    AuthenticationMethods publickey
    PasswordAuthentication no
    PermitTTY no
    AllowTcpForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTunnel no
```

No Windows, use `IBD_SFTP_REMOTE_DIRECTORY=/inbox` (caminho dentro do chroot). Homologue na VPS antes de ativar:

1. O OpenSSH real anuncia `posix-rename@openssh.com` (verifique com `sftp -vvv`). Sem essa extensão, o `rename` legado faz `link`+`unlink`; uma importação simultânea veria `st_nlink == 2` e colocaria um arquivo válido em quarentena, e o rename falha se o destino existir.
2. O arquivo enviado pelo cliente Windows chega como `0640`, com grupo `ibd-sftp`. O modo final é o modo pedido pelo cliente, mascarado por `-u 0027`; se chegar `0600`, o importador o rejeita.
3. O chroot, a recusa de shell e o envio `put` + `rename` funcionam com a chave real.
4. Avalie negar `symlink`, `hardlink@openssh.com` e `mkdir` com `internal-sftp -P`, confirmando a lista com `sftp-server -Q requests`. O receptor já os trata com segurança; negá-los reduz ruído e entradas para inspeção.
5. Uma importação e um `prune` executados pelas units reais confirmam que inbox e controle estão sob o mesmo bind mount do systemd.

**Bloqueios antes da implantação:** a conta Domínio existente foi autorizada pelo cliente, mas tem privilégios superiores à leitura; é necessária uma conta exclusiva de SELECT validada. O isolamento `snapshot` não foi homologado no SQL Anywhere real. A classificação da situação funcional e o modelo de acesso a todas as empresas ainda precisam de validação explícita do cliente. ACL/identidade das contas e permissões Linux não foram verificadas; leitura do SQLite pela conta web, agendamentos, monitoramento, restauração e backup externo ainda não foram exercitados na VPS. AUD-05/06/09 dependem dessas evidências operacionais. Não há parecer de prontidão para produção.
