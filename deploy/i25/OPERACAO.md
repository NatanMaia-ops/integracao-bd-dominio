# I25 — Receptor candidato para implantação

## Atualização I25.5 — candidata HTTPS

`https-receiver` usa UID 10003, monta apenas inbox, estado de ingestão, comprovantes em modo somente leitura e volume privado de credencial de máquina. O importador, UID 10002 e sem rede, monta a mesma inbox e grava os comprovantes. O painel não monta esses volumes. O proxy externo deve fornecer TLS validado; a topologia e os controles do proxy ainda precisam de homologação. O estado privado do importador contém custódia e histórico de incidentes: esses componentes estão no mesmo volume de controle nesta candidata.

O volume `IBD_MACHINE_SECRET_VOLUME` deve ser provisionado por administrador autorizado; o arquivo `/run/secrets/machine.json` deve pertencer ao UID 10003, ser regular, ter modo 0600 e conter os campos `sender`, `key_id`, `secret_hex` e `companies`. Nunca registrar valores reais em `.env`, imagens ou logs. O SQLite de ingestão deve ser criado e migrado explicitamente por procedimento revisado antes da inicialização; a aplicação não cria nem migra automaticamente. Inbox, ingestão e comprovantes exigem permissões e identidades POSIX verificadas. O receptor falha ao iniciar quando a configuração exigida não estiver disponível.

A candidata ainda não está aprovada para implantação. O backup coordenado, a recuperação, a retenção de nonces e comprovantes e o prazo total de transmissão permanecem para a continuação da I25.5.

### I25.5B — retenção em validação

Continuação: os testes sintéticos de migração das versões 1 e 2 preservaram nonce e intenção existentes; a confirmação da versão 2 também foi preservada. O prazo global HTTPS e a rodada integrada desta versão continuam pendentes.

O código de manutenção de ingestão oferece inspeção por padrão e exclusão explícita apenas de nonces datados fora de sua janela de validade. `--retention-seconds` acrescenta retenção após o vencimento do nonce; o padrão é 86400 segundos e os limites aceitos são 601 a 31536000 segundos. Nonces históricos sem data, entregas, intenções e confirmações permanecem preservados. O relógio regressivo e inconsistências verificadas no SQLite impedem a manutenção. A rotina legada `prune` recusa execução quando a custódia separada está configurada; não há limpeza automática homologada de comprovantes, tentativas, custódia ou quarentena. Não ativar a manutenção operacional antes da validação integrada e dos procedimentos de recuperação.

**Não implantado.** O runtime HTTPS foi exercitado em laboratório sintético local; a topologia real do proxy e os procedimentos de recuperação ainda não foram homologados. O transporte SFTP permanece suspenso. Não aceitar dados reais ou executar os comandos em produção sem autorização e validação próprias.

## Arquitetura e requisitos

Uma imagem contém o código atual de `src/integracao_bd_dominio` e dependências travadas em `requirements-linux.txt` (derivado de `requirements.txt` sem pyodbc, exclusivo do extrator Windows). O serviço web roda como UID/GID 10001, recebe o banco de relatórios somente para leitura e armazena identidades em volume separado; o importador executa sob UID 10002, grupos 10001/10003, rede `none`, uma vez por chamada, e compartilha `/receiver` e `/panel`. A manutenção usa os mesmos volumes, com backup separado. Não há servidor SFTP nem portas publicadas neste Compose. O provisionamento e integração com o proxy são externos e exigem validação.

Necessário confirmar: SO/arquitetura, versão Docker/Compose e BuildKit, CPU/RAM/disco, política de segurança e capacidade de hard links; proxy, nome HTTPS e certificado, rede Docker e endereço IP fixo do proxy; identidade/UID/GID efetivos, diretórios e volumes de dados, histórico e backups; volume/arquivo de segredos e fonte Unicode aprovada; frequência de importação e backup, recuperação de incidentes e responsável. **Não usar `*`, rede inteira, endereço do cliente ou IP mutável em `IBD_TRUSTED_PROXY_IP`**. Validar por `ipaddress.ip_address()` um único IP, o isolamento da rede e o acesso ao proxy antes de iniciar: qualquer contêiner capaz de acessar a porta e simular o IP confiado compromete a confiança nos cabeçalhos. O proxy deve sobrescrever `X-Forwarded-Proto` para `https`, descartar cabeçalhos do cliente e encaminhar somente por rede protegida. Não há suporte validado para um proxy de outra topologia; o healthcheck assume que o Uvicorn confia em `127.0.0.1`.

No host candidato, o operador pode executar `sh deploy/i25/preflight.sh /CAMINHO_EXISTENTE` para inspeção somente leitura; complementar com `docker context show`, `docker version`, `docker compose version`, `docker network inspect NOME_APROVADO`, `docker volume inspect NOME_APROVADO` e inspeção das configurações do proxy e TLS, sem publicar segredos. A disponibilidade de Docker ou acesso à VPS não foi verificada nesta etapa.

## Construção local futura, sem rede

Preparar um diretório `WHEELHOUSE_APROVADO` contendo **todos** os wheels Linux da arquitetura desejada, incluindo dependências transitivas e hashes compatíveis com `requirements-linux.txt` (derivado de `requirements.txt` sem pyodbc, exclusivo do extrator Windows); obter e aprovar a imagem base pelo digest do Dockerfile previamente, sem downloads nesta rodada. Verificar a origem e hashes do código atual, incluindo arquivos não rastreados relevantes, antes de criar o contexto. Substituir os placeholders por caminhos absolutos já aprovados:

```sh
docker build --pull=false --network=none --build-context app=./src --build-context wheels=/CAMINHO/WHEELHOUSE_APROVADO --build-context font=/CAMINHO/FONTE_LICENCIADA -f deploy/i25/Dockerfile -t ibd-receiver:CANDIDATO deploy/i25
docker image inspect ibd-receiver:CANDIDATO
```

`--network=none` restringe `RUN`, mas não garante que o BuildKit não consulte um registro ao resolver a imagem base. **Bloquear acesso externo do daemon/build por meio de isolamento previamente comprovado**, verificar o digest local antes do build e interromper se qualquer resolução exigir rede. Não usar wheel histórico do projeto. Registrar hash de cada arquivo Python/template/static do contexto e comparar com o conteúdo da imagem construída, inclusive `sync.py`, `web.py` e templates; executar `pip check`, startup, relatório PDF e importação v3 em laboratório antes de aprovar digest imutável. A presença da imagem não prova funcionamento. O bundle offline e disponibilidade das dependências nativas, incluindo licen?a e integridade da fonte TTF; ODBC n?o integra o receptor Linux, não foram comprovados.

## Provisionamento e inicialização futuros

Copiar `.env.example` para arquivo protegido fora do repositório, preencher valores revisados e usar explicitamente `--env-file /CAMINHO/APROVADO`; não incluir senha no arquivo. O segredo de sessão deve ser arquivo regular protegido legível apenas pela identidade web, com valor aleatório forte, montado como definido em Compose. Provisione contas individuais pelo procedimento `python -m integracao_bd_dominio.bootstrap_identity` e custódia separada; nunca registrar senha em argumentos, logs ou imagens. A raiz `/identity` precisa permitir escrita controlada ao UID 10001. O serviço `identity-backup` monta a identidade somente para leitura e um volume separado de backup; proprietário, permissões, WAL e funcionamento efetivo ainda exigem validação em Linux.

Volumes externos devem ser novos ou previamente aprovados, sem links, com permissões POSIX e ancestrais verificados. Usar o inicializador de laboratório `docker/mvp05b15-integrated/init-layout.py` apenas se revisado para os volumes exclusivos e nunca em volumes históricos. Inbox/control devem compartilhar filesystem; inbox exige proprietário/grupo e proteção compatíveis com `receiver_layout`, controle privado do importador e panel gravável pelo importador e legível ao grupo web. Inicializar uma vez o histórico de incidentes vazio pelo comando real abaixo, após comprovar layout e exclusividade; não fabricar marcadores nem executar em estado existente:

```sh
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json run --rm --entrypoint python importer -m integracao_bd_dominio.maintenance init-incidents --inbox /receiver/inbox
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json up -d web
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json ps
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json --profile importer run --rm importer
```

Configurar `IBD_ALLOW_SNAPSHOT_V3=yes` somente mediante decisão explícita, na aplicação e no importador. Validar primeiro com fixture sintético. Sem inicialização ou agendamento automáticos implícitos, a execução periódica do importador precisa ser definida pelo operador. Validar o healthcheck por dentro do contêiner e o acesso autenticado pelo proxy HTTPS. O healthcheck confirma resposta da aplicação, não correção funcional ou sincronização.

## Backup, recuperação e atualização

O banco de relatórios usa SQLite e a conexão existente não altera explicitamente `journal_mode`: deve-se consultar o modo efetivo e não presumir DELETE ou WAL. O backup usa `sqlite3.Connection.backup()` sobre conexão de leitura, checagem de integridade e publicação sem sobrescrita; não copiar apenas o arquivo ativo, que pode omitir conteúdo do WAL. Diretório `/backups` deve ser privado e validado antes de usar. Exemplos, **somente em rodada autorizada**:

```sh
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json --profile maintenance run --rm maintenance backup --database /panel/painel.sqlite3 --backup-dir /backups
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json --profile maintenance run --rm identity-backup --database /identity/identity.sqlite3 --backup-directory /identity-backups --confirm-custody-reviewed
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json stop web
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json --profile maintenance run --rm maintenance restore --backup-file /backups/ARQUIVO_APROVADO.sqlite3 --database /panel/painel.sqlite3 --backup-dir /backups --inbox /receiver/inbox --offline-confirmed
docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json up -d web
```

Antes de restaurar, interromper também agendamentos, importadores e quaisquer leitores/escritores, reconciliar estado/custódia e validar integridade e procedência do backup. O comando restaura somente SQLite do painel e cria backup do anterior: não restaura identidades, histórico de incidentes ou arquivos da inbox. Usar `backup-incidents` e `restore-incidents` existentes e procedimentos próprios de identidade; restauração coordenada e validação de consistência precisam ser ensaiadas antes de operação real.

Para atualizar, produzir e validar uma nova imagem imutável e cópias verificadas dos estados; registrar digest anterior, alterar somente `IBD_IMAGE` no arquivo protegido e recriar apenas `web` após autorização. Para rollback, parar web e agendamento, verificar compatibilidade do estado/schema e executar a imagem anterior por digest; restauração de dados é operação separada. Em caso de falha preservar inbox, controle, quarentena, banco e logs; consultar `docker compose ... ps` e `docker compose ... logs --tail 100 web` com acesso restrito, sem exportar segredos ou dados pessoais. Encerrar com `docker compose ... stop web`, sem `down -v`, prune ou remoção automática. Logs de aplicações e proxy devem ser revistos e limitados pelo operador.

## Próxima rodada sintética

Depois de completar pré-requisitos e obter autorização única, validar `docker compose --env-file /CAMINHO/APROVADO -f deploy/i25/compose.json config --quiet`, construir a imagem com os comandos acima em ambiente sem saída externa, verificar hashes e dependências, provisionar volumes descartáveis exclusivos, testar inicialização, HTTPS pelo proxy controlado, healthcheck, autenticação, importação sintética v1/v3, persistência após reinício, backup/restauração e rollback. Não usar a VPS real nessa rodada nem declarar SFTP homologado por simulação.


## I25.5B - prazo operacional HTTPS

O envio usa processo filho spawn, com prazo global padrao de 60 segundos e timeout individual de 30 segundos. O prazo global e contabilizado desde antes da inicializacao; apos expirar, o filho e encerrado e a entrega fica nao confirmada, com o UUID preservado para reconciliacao. Nao ha repeticao automatica. A inicializacao do processo pode bloquear e nao tem limite garantido; o encerramento tambem depende do sistema operacional. Os testes locais usam processos sinteticos e transporte simulado, nao constituindo homologacao HTTPS real ou autorizacao de producao.


## I25.5B - tentativa de homologacao integrada

A rodada integrada nao foi executada nesta tentativa: o cliente Docker nao estava disponivel no Windows nem no Ubuntu WSL; a distribuicao docker-desktop informou que nao suporta executar o cliente diretamente. Nenhuma imagem candidata, volume ou servico novo foi criado. A configuracao Compose foi inspecionada estaticamente, sem validacao pelo Compose. Na copia local, 42 testes direcionados de prazo HTTPS, transporte, retencao, custodia e configuracao passaram. O emissor sintetico de laboratorio recebeu protecao de entrada para multiprocessing spawn. Esses resultados nao homologam HTTPS real, concorrencia integrada ou recuperacao. A I25.5B permanece aberta, aguardando ambiente Docker operacional e nova rodada integrada autorizada.


## I25.5B - ensaio integrado parcial em 04/12/2026

Candidata ibd-i255b-final:local, ID sha256:1f39c91a9b35d22ca33927ce681f00c3b804016d68808366a5174106ad55bc71. Compose config passou. BuildKit consultou metadados do registro da imagem base fixada por digest; dependencias Python vieram do wheelhouse com hashes. Em rede e volumes exclusivamente sinteticos, HTTPS real supervisionado publicou um snapshot v3; importador sem rede importou uma vez. Depois de reiniciar receptor e painel, painel autenticado, escopo e PDFs passaram; reenvio dos mesmos bytes retornou duplicate e importador retornou zero. Proxy precisou ser reiniciado para atualizar o endereco do receptor apos reinicio; duas tentativas manuais anteriores ficaram nao confirmadas. TLS sintetico bloqueado expirou em 1,004 s para prazo de 1 s e nao deixou filho ativo. Manutencao executada encontrou zero nonces elegiveis; preservacao sob exclusao efetiva e concorrencia conjunta nao foram demonstradas. Nao foram demonstradas reconciliacao de publicacao indeterminada nem preservacao do ultimo snapshot diante de falha controlada. Servicos e proxy foram parados sem portas publicadas; volumes ibd-i255b-final-* foram preservados. I25.5B permanece aberta ate demonstrar criterios faltantes. Nao e homologacao de producao.


## I25.5B - criterios restantes, ensaio parcial

A imagem ibd-i255b-final:local corresponde ao ID sha256:1f39c91a9b35d22ca33927ce681f00c3b804016d68808366a5174106ad55bc71; foram reutilizados os volumes sinteticos e registrado o estado agregado inicial em artifacts/i255b-state-before.json. A manutencao identificou e excluiu um nonce elegivel; um futuro e um historico sem data foram preservados. Requisicao autenticada expirada foi rejeitada e reenvio legitimo retornou duplicate. A preservacao integral de registros preexistentes precisa ser conferida por identidade. Um relay sintetico recebeu resposta 201 do receptor e a reteve ate o emissor expirar; reenvio retornou duplicate, mas o importador retornou zero e a reconciliacao completa de comprovantes e importacao precisa de verificacao adicional. Carga com hash adulterado recebeu 400, o hash agregado do SQLite do painel permaneceu 582f0a7d931c78fd69f4f956d04c60405bbb07762b18295fd4c8bd2ff3075776 e o painel permaneceu funcional. Nao houve ensaio com sobreposicao temporal demonstravel de manutencao, receptor e importador; I25.5B permanece aberta. Os containers do ensaio foram parados e volumes preservados; estado final em artifacts/i255b-state-after.json. A resolucao automatica do proxy apos reinicializacao fica para validacao definitiva na I26. A inicializacao spawn nao tem prazo absoluto. Comprovantes, tentativas e incidentes sao preservados sem descarte automatico; monitorar armazenamento.


## I25.5B - conferencia final sintetica

A candidata ibd-i255b-final:local manteve ID sha256:1f39c91a9b35d22ca33927ce681f00c3b804016d68808366a5174106ad55bc71; nao foi reconstruida. Comparacao individual com i255b-state-before.json confirmou hashes da entrega original, intencao, confirmacao, quatro arquivos de custodia e comprovante. O ensaio anterior removeu um nonce elegivel, preservou futuro e historico sem data, rejeitou requisicao autenticada expirada e aceitou reenvio legitimo como duplicate: PASS retencao.

O UUID dd6dabad-edc8-4db2-a2c0-81efbf3d1f6d da primeira perda de resposta foi validado mas marcado superseded, pois tinha a mesma data de geracao do snapshot ativo; por isso o importador retornou zero. Novo snapshot sintetico 9f7b2e85-5400-422c-81b0-79c738eee9fe, com data atual, foi publicado com resposta 201 retida ate expiracao do emissor; reenvio retornou duplicate, importador retornou 1 e depois 0. Intencao, confirmacao, recibo, custodia imported e integridade do painel foram correlacionados. Hash snapshot 804e1044c2601c47347ad51d40aa8cf2c49151d9cdb85cf2614057f0f794e235; hash manifesto df2884a6c1dc7595dea8ebf36d7e47fa4945f0c988d6f20b07676331270ab42d. PASS reconciliacao.

Concorrencia: trava SQLite BEGIN IMMEDIATE liberada somente apos importador concluir com zero; manutencao e envio HTTPS ocorreram durante a trava. Tempos Docker UTC: trava 12:54:37.310 a 12:54:38.922; manutencao 12:54:37.691 a 12:54:38.983; envio 12:54:37.968 a 12:54:39.045. Manutencao excluiu um nonce elegivel e envio retornou duplicate; intencao sintetica pendente permaneceu sem confirmacao, registros e hashes originais preservados. Primeira tentativa do sincronizador falhou por permissao do volume de sinais; foi corrigida apenas nesse volume e repetida. Receptor UID 10003 e painel UID 10001 nao montam custodia; controle e custodia em volumes distintos, UID 10002 e sem permissoes para outros. PASS concorrencia e isolamento.

Os servicos e processos de laboratorio foram parados; nenhum container ativo ou porta publicada associada ao ensaio foi observado; volumes e artefatos preservados. Ultimo snapshot valido ja aprovado na rodada anterior. Parecer I25.5B: homologacao sintetica concluida, sem homologacao ou autorizacao de producao. A inicializacao spawn nao tem garantia temporal absoluta; comprovantes, tentativas e incidentes permanecem sem descarte automatico, exigindo monitoramento de armazenamento. A recuperacao automatica do proxy apos mudanca de endereco fica para I26.


## I25.5C - trabalho parcial

A captura e restauracao coordenadas ainda nao foram implementadas nem homologadas. Uma primeira validacao local de manifesto e integridade foi adicionada em coordinated_backup.py; seus testes direcionados cobrem arquivos ausentes e adulterados, mas nao demonstram seguranca integral, captura consistente, preservacao de permissoes ou recuperacao funcional. Esse modulo nao constitui procedimento operacional de backup e nao deve ser usado para restaurar dados. A candidata I25.5B e seus volumes foram apenas inspecionados; nao foi produzido backup nem iniciado servico nesta tentativa. Permanecem pendentes coordenacao da parada dos escritores, captura consistente de todos os componentes, publicacao segura, restauracao isolada e ensaio funcional completo.


## I25.5C - ajuste de inventario

A inspe??o somente leitura dos volumes sint?ticos confirmou panel/painel.sqlite3, identity/identity.sqlite3 e ingestion/state.sqlite3. Corrigido o nome esperado pelo validador para panel/painel.sqlite3; dois testes direcionados passaram. N?o foram implementados captura, parada e retomada coordenadas nem restaura??o; nenhum backup foi criado. I25.5C permanece aberta e o validador isolado n?o autoriza opera??o de recupera??o.


## I25.5C.1 - captura sintetica experimental

Implementados scripts/i255c_capture.py e scripts/i255c_capture_helper.py. No projeto sintetico exclusivo ibdi255c1, o controlador registrou writer ativo, parou-o, conferiu volumes sem containers ativos, capturou sete volumes com mounts de origem somente leitura e retomou writer. O backup sint0002 no volume privado ibd-i255c1-backup foi validado com coordinated_backup.py e integrity_check SQLite; comparacao de 11 entradas confirmou UID, GID e modo no original e na copia. Captura observada: 2,356 s. Falha por banco ausente deixou diretorio parcial privado, nao publicou invalid0002 e retomou writer; 2,423 s. Uma tentativa de sobrescrita de sint0001 foi recusada. Backups sint0001 e sint0002 e artefatos parciais foram preservados. Os bancos usados sao fixtures SQLite sinteticas minimas, nao bancos funcionais da aplicacao; a recuperacao nao foi ensaiada.

O comando experimental no laboratorio e: python scripts/i255c_capture.py --project ibdi255c1 --compose artifacts/i255c1-compose.json --env-file artifacts/i255c1.env --backup-volume ibd-i255c1-backup --backup-id NOVO_ID --image ibd-i255b-final:local --schedulers-stopped yes. O backup fica dentro de volume Linux, com manifesto e metadados em receiver/.ibd-backup-metadata.json; a fonte nao inclui volumes de credenciais. A opcao schedulers-stopped e uma declaracao, nao interrompe agendamentos nem impede inicio concorrente de containers por terceiros. A verificacao de containers ocorre antes da captura e nao elimina a corrida entre verificacao e publicacao. Dessa forma, nao ha garantia de exclusividade e este procedimento NAO esta homologado para uso operacional; I25.5C.1 continua aberta. Laboratorio encerrado e volumes preservados.


## I25.5C.1-R - captura fria sint?tica

O controlador scripts/i255c_capture.py usa lock exclusivo Windows para impedir duas capturas cooperativas simult?neas, registra servi?os ativos, interrompe servi?os Compose do projeto, verifica containers Compose ainda ativos que montem volumes de origem antes da captura e ap?s publica??o, usa auxiliar Linux com origens read-only, valida manifesto e SQLite e retoma os servi?os originais em finally. A op??o declarativa schedulers-stopped foi removida. Administradores ou processos externos com acesso administrativo ao Docker podem iniciar containers sem respeitar o lock cooperativo.

No projeto sint?tico ibdi255c1, c1r03 foi publicado no volume ibd-i255c1-backup; valida??o reportou sete componentes e 11 entradas de metadados UID/GID/modo, coincidentes com a origem. O escritor iniciou e voltou ativo ap?s captura bem-sucedida (2,738 s). Falha controlada por volume panel vazio retornou c?digo 1, n?o publicou c1fail02 e retomou writer (2,097 s). c1r02 anterior permanece preservado e captura c1r03 n?o sobrescreve nomes existentes. Containers de teste est?o parados. Os bancos de origem eram fixtures SQLite sint?ticas m?nimas, n?o uma aplica??o funcional com usu?rio e snapshot; esta rodada comprova o procedimento de captura, mas n?o recupera??o funcional nem dados reais. N?o incluir segredos depende do invent?rio autorizado de volumes; volumes de credenciais n?o s?o lidos. A I25.5C.1 tem procedimento e captura sint?ticos aprovados dentro desse limite.

Comando: python scripts/i255c_capture.py --project ibdi255c1 --compose artifacts/i255c1-compose.json --env-file artifacts/i255c1.env --backup-volume ibd-i255c1-backup --backup-id NOVO_ID --image ibd-i255b-final:local.


## I25.5C.2 - restauracao ainda nao homologada

Foi iniciado um auxiliar de restauracao e um controlador que restringe prefixo dos volumes novos. A primeira execucao no backup sint0002/c1r03 falhou no auxiliar, que retornou somente mensagem generica; portanto nao ha evidencia de validacao completa, recuperacao funcional ou falhas controladas. Nenhum container de aplicacao restaurado foi iniciado. Os volumes historicos I25.5B e o backup foram preservados. I25.5C permanece aberta; nao usar scripts/i255c_restore.py operacionalmente ate diagnosticar a causa e concluir ensaio funcional com snapshot e identidade sinteticos.


## I25.5C.2-R - diagnostico e restauracao basica parcial

Causa raiz da falha anterior: a restaura??o verificava hashes de todos os arquivos do manifesto, mas omitia copiar receiver/.ibd-backup-metadata.json, que tamb?m est? listado no manifesto. Al?m disso, n?o aplicava metadados ? raiz de cada volume. O auxiliar foi corrigido, agora informa fase sanitizada e valida manifesto, c?pia, UID/GID/modos, hashes e integridade SQLite. Backup c1r03 restaurado para sete volumes novos ibd-restore-synthetic-r5-* e marcou RESTORE_VALIDATED; servi?os n?o iniciados.

A homologa??o funcional n?o p?de avan?ar: docker compose config resolvido para deploy/i25/compose.json e artifacts/i255b-final.env n?o cont?m servi?os/importer sem perfil e n?o declara volums custody e receiver exigidos pelo controlador. A captura funcional recusou-se antes de ler ou parar volumes. Backup funcional n?o foi criado, app restaurada n?o foi iniciada e requisitos de login, PDFs e ingest?o n?o foram demonstrados. Candidata e volumes I25.5B preservados. A restaura??o c1r03 cobre fixtures m?nimas e n?o prova a recupera??o funcional. A I25.5C permanece aberta.


## I25.5C.2-R2 - homologacao funcional parcial

Causa Compose: os componentes custody, receiver e ingestion e o importer pertencem a servicos dos perfis importer/maintenance. O controlador resolvia config sem esses perfis. Ambos os controladores agora ativam os perfis ao resolver a configuracao. Validacao docker compose config com importer e maintenance mostrou sete volumes fisicos distintos: panel, identity, ingestion, inbox, custody, receipts, receiver.

Backup funcional functional02 criado no volume ibd-i255c2-functional-backup a partir dos volumes sint?ticos I25.5B preservados. Restauracao em sete volumes ibd-restore-synthetic-functional-* marcou RESTORE_VALIDATED. Credencial de m?quina sint?tica foi provisionada em volume separado. Web e receptor restaurados ficaram saud?veis. Teste de login, permiss?es por empresa, consultas f?rias/ASOs e PDFs retornou LINUX_AUTH_DASHBOARD_SCOPE_PDF=PASS. Reenvio do snapshot anterior retornou duplicate; snapshot novo foi publicado; importer reportou 1 novo snapshot. Servi?os restaurados e proxy foram parados ao final. Imagem preservada, sem rebuild.

Os ensaios de recusa para backup adulterado/incompleto, destino n?o vazio e falha na c?pia n?o foram conclu?dos nesta rodada. A original e backup foram preservados operacionalmente; compara??o final de conte?do ainda n?o foi registrada. Portanto I25.5C permanece aberta at? completar falhas controladas e confer?ncia das origens.


## I25.5C.2-R3 - restauracao suportada e recusas verificadas

Para restaurar, use sempre o controlador, que valida o bundle antes de copiar e cria destinos vazios com prefixo sintetico exclusivo. Substitua os valores de backup, projeto Compose, arquivo de ambiente, imagem e prefixo conforme o laboratorio autorizado:

```powershell
python scripts/i255c_restore.py `
  --project ibd-restore-synthetic-NOVO `
  --compose artifacts/compose-sintetico.json `
  --env-file artifacts/ambiente-sintetico.env `
  --backup-volume VOLUME_BACKUP `
  --backup-id ID_VALIDADO `
  --image IMAGEM_CANDIDATA `
  --destination-prefix ibd-restore-synthetic-novo-
```

O controlador nao inicia servicos. Provisione segredos separadamente; em seguida, use o gate com o Compose e ambiente do destino:

```powershell
python scripts/i255c_start_restored.py `
  --compose deploy/i25/compose.json `
  --env-file artifacts/ambiente-sintetico.env `
  --project ibd-restore-synthetic-NOVO
```

Esse gate exige `RESTORE_VALIDATED` nos sete volumes e ausencia de `RESTORE_INCOMPLETE`. Falha durante a copia invalida o marcador e grava `RESTORE_INCOMPLETE`; investigue e restaure apenas em volumes novos. Nao reutilize volumes incompletos nem ignore o gate no procedimento operacional.

Em 2026-12-04, o bundle sintetico `functional02` foi validado em modo somente leitura (31 arquivos, tres SQLite integros, 45 entradas de UID/GID/modo). Os ensaios negativos em copias e volumes separados confirmaram: adulteracao de arquivo e remocao de componente recusadas antes de tocar destinos; destino nao vazio recusado com sentinela preservada; falha de copia marcada incompleta e bloqueada pelo start gate. Um teste descartavel confirmou os sete marcadores no caminho de sucesso. A comparacao atual com os volumes de origem encontrou equivalencia logica dos bancos e correspondencia dos demais arquivos e permissoes; nao havia uma linha de base individual antiga, portanto nao se atribuem mudancas historicas a captura. Imagem e volumes historicos foram preservados.

O gate e cooperativo com o procedimento: um administrador externo com acesso ao Docker pode iniciar containers ignorando-o. Estes ensaios sao sinteticos, nao homologam dados reais nem producao. Preserve backups e volumes de evidencia; nao executar `down -v`, prune ou exclusoes como limpeza automatica.



## I25.5D - identificacao da candidata sintetica

Candidata desta regressao: `ibd-i255d-final:20261204-r01` (`sha256:a413adb4bb5cff03b1d14cc912331e04fa741c43aaa3c1c9b1d05a1131087db4`, Linux/amd64). A imagem I25.5B `ibd-i255b-final:local` (`sha256:1f39c91a9b35d22ca33927ce681f00c3b804016d68808366a5174106ad55bc71`) permanece preservada. Versao Python do pacote: `integracao-bd-dominio 0.1.0`. Identidade do pacote operacional externo: I25.5D-r1; hashes detalhados em `artifacts/i255d-artifact-manifest-20261204.json`.

O Dockerfile usa `deploy/i25/requirements-linux.txt` com instalacao `pip --no-index --require-hashes`, base Python 3.12.14-slim-bookworm fixada por digest e fonte local da aplicacao em `src/`. As 25 dependencias requeridas tem wheels locais correspondentes a hashes do arquivo de requisitos; wheel extra `pyodbc` nao e instalada. `uv.lock`/`pyproject.toml` identificam o pacote e a resolucao de desenvolvimento, enquanto `requirements-linux.txt` e a lista efetiva da imagem Linux. O inventario registra hashes de fonte, configuracao, lock, dependencias e controladores.

Build reproduzivel usada:

```powershell
docker buildx build --pull=false --network=none --load `
  --build-context app=./src `
  --build-context wheels=./artifacts/i251r-wheelhouse-linux `
  --build-context font=./artifacts/i251r-font `
  -f deploy/i25/Dockerfile `
  -t ibd-i255d-final:20261204-r01 deploy/i25
```

A imagem base e wheels estavam no armazenamento local e as etapas de dependencias foram atendidas pelo cache local; nao houve download de dependencias. O registro do BuildKit tambem mostra resolucao de metadados/solicitacao de token para a referencia da base. Assim, este comando nao prova isolamento absoluto de rede para resolucao de metadados, apesar dos sinalizadores `--pull=false` e `--network=none`. Nao executar nova consulta a registry sem autorizacao especifica. A limitacao esta registrada para que a cadeia seja revalidada antes de distribuicao.

O Compose continua usando volumes externos exclusivos e rede do proxy definida pelo ambiente. A imagem executa web com UID 10001, importador com UID 10002 e receptor com UID 10003; os servicos usam rootfs somente leitura, capabilities removidas e `no-new-privileges`. Segredos operacionais devem ser provisionados separadamente, com arquivos protegidos; eles nao integram a imagem, wheelhouse ou manifesto de artefatos. Os controladores `scripts/i255c_capture.py`, `scripts/i255c_restore.py`, `scripts/i255c_start_restored.py` e `scripts/i255c_capture_helper.py` sao ferramentas executadas no host/auxiliar Docker e nao sao copiados para a imagem. Nao inicializar uma restauracao sem o gate `RESTORE_VALIDATED`.

Smoke de repeticao, sempre cria projeto/rede/volumes sinteticos exclusivos e preserva os volumes gerados:

```powershell
.venv/Scripts/python.exe scripts/homologacao/i255d_smoke.py
```

A execucao de 04/12/2026 usou projeto `i255d-smoke-57d5cdfd`; prefixo de volumes de origem `ibd-i255d-smoke-57d5cdfd-`, bundle `i255d-smoke-57d5cdfd-bundle` e destinos `ibd-restore-synthetic-i255d57d5cdfd-*`. HTTPS supervisionado, importacao v3, login/escopo, consultas, PDFs, duplicate, segunda importacao idempotente, rejeicao de payload adulterado e preservacao do snapshot passaram. A captura parou e retomou os dois servicos que estavam ativos. Captura e restauracao validaram os sete componentes, os metadados/hash do bundle e os tres SQLite; sete marcadores `RESTORE_VALIDATED` foram conferidos. O controlador nao iniciou os servicos restaurados. Evidencia: `artifacts/i255d-smoke-20261204-r8.txt`. Containers e proxy foram removidos/parados e a rede isolada foi removida; volumes sinteticos foram preservados.

Para iniciar e parar em laboratorio aprovado, mantenha o arquivo de ambiente protegido e use o Compose ja validado com os perfis necessarios:

```powershell
docker compose --env-file $EnvFile -f deploy/i25/compose.json --profile importer --profile maintenance config --quiet
docker compose --env-file $EnvFile -f deploy/i25/compose.json up -d web https-receiver
docker compose --env-file $EnvFile -f deploy/i25/compose.json stop web https-receiver
```

A importacao continua sendo execucao controlada, nao servico persistente: use o perfil `importer` e o procedimento local de reconciliacao. Backup e restauracao coordenados sao conduzidos pelos controladores da I25.5C documentados acima; nao usar comandos de restauracao SQLite isolados como substituto do bundle coordenado.

## I25.5D-R - build offline e distribuicao local (2026-12-04)

A candidata de distribuicao e `ibd-i255d-final:20261204-r02-offline`, Linux/amd64, ID `sha256:766a36d052659358bc0fc9dda790d5f6e4d3e62b674285f6d68cc11570921e8b`. A candidata I25.5D anterior (`ibd-i255d-final:20261204-r01`) e a imagem I25.5B continuam preservadas.

A primeira tentativa usou BuildKit e seu log registrou resolucao de metadados e pedido de token ao registry. Ela nao demonstra build offline. A nova build usou o builder classico do Docker, com `DOCKER_BUILDKIT=0`, base ja presente no daemon, `--pull=false`, `--no-cache` e `--network=none` no comando de build. A base foi identificada pelo mesmo ID fixado no Dockerfile: `sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e`. O log da build bem-sucedida mostra `FROM` servido pela imagem local e nao contem etapas de resolucao de metadados, autenticacao ou pull. O pip usa `--no-index --require-hashes` e as wheels locais verificadas. A verificacao de rede e baseada no caminho efetivo do builder, nos argumentos e no log; nao foi feita captura de pacotes do host.

O Dockerfile de producao nao foi alterado. Para contornar a incompatibilidade entre o builder classico e a sintaxe BuildKit `RUN --network=none`, foi criado um contexto offline equivalente em `artifacts/i255d-offline-context-20261204-r01/`: ele copia 54 arquivos de runtime de `src/`, o arquivo de requisitos, wheels e fontes. A linha de instalacao continua sem indice, e o modo de rede e aplicado no comando de build. O primeiro ensaio classico, que manteve `RUN --network=none`, falhou antes de produzir uma imagem; sua evidenca foi preservada em `artifacts/i255d-offline-build-20261204-r01.txt`. O ensaio corrigido terminou com codigo 0 em 19,62 s. O builder classico esta depreciado pelo Docker e pode deixar de existir em versoes futuras.

Com a base ja carregada/tagueada localmente, o comando reproduzivel usado foi:

```powershell
$env:DOCKER_BUILDKIT = '0'
docker build --pull=false --no-cache --network=none `
  -f artifacts/i255d-offline-context-20261204-r01/Dockerfile `
  -t ibd-i255d-final:20261204-r02-offline `
  artifacts/i255d-offline-context-20261204-r01
Remove-Item Env:DOCKER_BUILDKIT
```

O contexto e os artefatos de entrada devem ser preservados para repetir essa build sem rede. O pacote `integracao-bd-dominio` continua na versao 0.1.0. A comparacao encontrou o mesmo hash canonico nos 54 arquivos de runtime em `src/`, r01 e r02 (`16771f844522b127441663b1f8f4f15abd21cd304be740d9f5c9b83989acd683`), a mesma configuracao operacional, o mesmo inventario/versoes de pacotes instalados e as mesmas camadas da imagem-base. `pip check` passou e `pyodbc` esta ausente da imagem Linux. As 25 wheels requeridas permanecem verificadas pelo arquivo de requisitos; a wheel extra `pyodbc` nao foi instalada.

Smoke integrado sintetico da r02: passou em 84,42 s no projeto `i255d-smoke-88d654b0`. O ensaio confirmou HTTPS real na rede isolada com publicacao supervisionada, importacao v3, login/escopo por empresa, consultas e PDFs, reenvio `duplicate`, importacao unica de snapshot novo, rejeicao de carga adulterada preservando o ultimo snapshot, captura/restauracao coordenadas e integridade dos tres SQLite. Evidencia: `artifacts/i255d-smoke-offline-r02-20261204.txt`. A regressao integral nao foi repetida: nao houve mudanca nos arquivos da aplicacao nem nas dependencias; reutiliza-se a evidencia I25.5D de 2.863 aprovados, 100 ignorados e zero falhos.

Arquivo local de distribuicao: `artifacts/ibd-i255d-final-20261204-r02-offline.tar`, 82.121.728 bytes, SHA-256 `725faf3b18c699d7d14a0147de89ccc3bb414e4f40f0c359014dd2657491f975`. Manifesto operacional: `artifacts/i255d-distribution-manifest-20261204-r02.json`. O tar contem a imagem, nao credenciais. O daemon informa ID `sha256:766a36d052659358bc0fc9dda790d5f6e4d3e62b674285f6d68cc11570921e8b`; o blob de configuracao indicado no tar tem SHA-256 `sha256:cba0cb4095c7befd37767fb1c0f7cbaffd2555eff3e2458f51ad99f0bac53d31`. Sao identificadores distintos: a tag, os 11 DiffIDs do filesystem e a configuracao de runtime foram comparados entre o daemon e o arquivo e coincidiram. Para verificar o arquivo em outra copia, execute `Get-FileHash -Algorithm SHA256 artifacts/ibd-i255d-final-20261204-r02-offline.tar` antes de `docker load`.

No encerramento, nao havia containers do projeto smoke nem sua rede; os dez volumes exclusivamente sinteticos foram preservados. Nao havia listeners locais nas portas 8000, 8001 ou 8443. A imagem candidata anterior tambem foi preservada. O sucesso desta build valida a rota offline para este ambiente Docker; nao substitui a homologacao de infraestrutura nem autoriza deploy. A inicializacao spawn sem limite temporal absoluto, a recuperacao automatica do proxy pendente para I26, e a preservacao de comprovantes/tentativas/incidentes com monitoramento do armazenamento continuam como limitacoes aceitas.

Pendencias de implantacao, sem execucao nesta etapa: validar infraestrutura, enderecos e proxy no destino; a recuperacao automatica do proxy apos mudanca de endereco do receptor permanece para I26. Tambem se mantem a falta de limite temporal absoluto na inicializacao spawn e a politica de preservar comprovantes/tentativas/incidentes sem descarte automatico, com monitoramento do armazenamento. A regressao e smoke sao sinteticos e nao equivalem a homologacao operacional ou de producao.

## I26.1 - proxy e armazenamento no laboratorio

O Compose usa uma rede externa e nao instala proxy. No laboratorio, Nginx 1.30.6 foi configurado com `resolver 127.0.0.11 valid=2s ipv6=off;`, `resolver_timeout 2s;` e `location / { set $receiver https-receiver; proxy_pass http://$receiver:8001; }`. O resolvedor 127.0.0.11 e especifico da rede Docker; esta configuracao e uma referencia sintetica, nao uma configuracao de producao. O proxy futuro deve resolver novamente o nome do servico em tempo de execucao, limitar o tempo de cache e tratar falha temporaria sem afirmar entrega; deve manter TLS, autenticação, limite do corpo, rede isolada e sobrescrever os cabecalhos de encaminhamento conforme as regras anteriores. Validar a configuracao e a mudanca efetiva de endereco na infraestrutura de destino. Nao depender de reinicio manual do proxy.

Os servicos permanentes web e https-receiver usam `restart: unless-stopped`; importador e manutencao permanecem sob demanda com `restart: no`. Healthchecks indicam prontidao basica e nao garantem entrega. A parada administrativa intencional deve continuar parada ate retomada pelo operador. Nao ha retry automatico de publicacao ou importacao.

Para monitorar armazenamento, registrar periodicamente `df -h` e `df -i` no filesystem que abriga os volumes Docker e backups; no Docker Desktop, considerar o filesystem da VM e o espaco disponivel para seu disco virtual no host. Para cada volume persistente autorizado, usar auxiliar Linux ja aprovado, sem rede e com o volume montado somente leitura: `docker run --rm --pull=never --network none --mount type=volume,source=VOLUME,target=/data,readonly IMAGEM_APROVADA du -sk /data`. Repetir para inbox, custody, receipts, receiver (inclui controle, incidentes e quarentena), ingestion, panel, identity, backups e identity-backups; investigar subdiretorios por `du -sk /data/*` somente quando necessario, sem imprimir conteudo ou segredos. Excluir volumes de credenciais do relatorio. Registrar tamanho e horario e comparar com a medicao anterior.

Definir no procedimento local limiares configuraveis de alerta e critico, por exemplo 80% e 90% de ocupacao, e uma reserva minima em bytes adequada a maior carga e ao backup; tambem alertar por crescimento abrupto ou falta de inodes. Diante de limite critico ou capacidade insuficiente, interromper agendamentos de escrita e novas ingestões de forma coordenada, preservar evidencias, informar o responsavel e ampliar capacidade ou transferir backups por procedimento autorizado. Retomar apenas apos verificar espaco e integridade. Nenhum descarte automatico de comprovantes, tentativas, incidentes, quarentena ou backups foi introduzido.

Em ensaio sintetico, o receptor mudou de 10.239.82.2 para 10.239.82.4 e o proxy voltou a responder em 1,500 s sem ser reiniciado. A tentativa durante a parada nao recebeu confirmacao positiva; apos retomada, reenvio do snapshot anterior retornou duplicate e novo snapshot foi importado uma vez. Painel reiniciado preservou login e dados; carga adulterada nao alterou o ultimo snapshot. O ensaio nao prova reconciliacao especifica do payload criado durante a indisponibilidade: o reenvio verificado foi o snapshot anteriormente confirmado. Evidencia `artifacts/i261-resilience-lab-20261204-r02.txt`. A topologia de laboratorio nao publicou portas no host e nao altera o Compose principal para incluir proxy. Containers e rede do ensaio foram encerrados; volumes preservados.

O ensaio complementar `artifacts/i261-reconciliation-20261204-r04.txt` demonstrou a reconciliacao do mesmo envio interrompido: UUID `6a8dbe45-c222-4517-bdaa-46562dd58912`, snapshot SHA-256 `0df2df73d0addfd81a7a58d9f1148578809c589d36719db03340257ee87494ec`, manifesto SHA-256 `0c11a5b6d5ae542699133ca7e55ea44de06263ceb19e8695dd2efe10ebf9a7b4`. O cliente supervisionado retornou `unconfirmed` com receptor parado; o painel manteve o snapshot anterior. O mesmo par retornou `published` apos a recuperacao sem reiniciar o proxy; o importador processou um snapshot. Outro envio retornou `duplicate` e a proxima importacao processou zero. Em r03 a ultima tentativa falhou sem registrar o resultado sanitizado; a causa nao foi determinada. A rodada r04 passou em 50,74 s e preservou as evidencias sinteticas. O resultado encerra a pendencia de reconciliacao em laboratorio, sem substituir validacao da topologia de proxy futura.

## I26.2 - procedimentos em validacao

As ferramentas de captura, restauracao e tarefas `scripts/i255c_run_managed.py` usam um arquivo de bloqueio cooperativo persistente em `artifacts/.i255c-capture.lock`. O operador deve executar todas as tarefas periodicas pelo executor gerenciado, a partir da mesma copia operacional e filesystem de bloqueio; por exemplo, `python3 scripts/i255c_run_managed.py --project PROJETO --compose deploy/i25/compose.json --env-file AMBIENTE importer`. A rotina usa bloqueio nao bloqueante, portanto agendamentos sobrepostos falham em vez de executarem simultaneamente. Nao remover ou substituir o arquivo de bloqueio enquanto houver processos em execucao. Comandos diretos de Docker ou Compose nao cooperam com esse mecanismo; acesso administrativo externo permanece fora desta protecao. A captura interrompe e retoma os servicos ativos e verifica montagens gravaveis conhecidas antes e depois da captura. Nao ha garantia contra criacao concorrente por administrador externo.

Para restaurar, os sete volumes precisam ser exclusivos, vazios e inativos. O prefixo sintetico permanece aceito; para outro prefixo, informar a mesma string em `--destination-prefix` e `--authorized-destination-prefix`, apos revisar o inventario e assegurar que nao corresponde a volumes de origem. O gate `i255c_start_restored.py` exige `--image` e `--image-id`, verifica o ID local e a referencia Compose, exige os sete marcadores validos com a mesma identificacao e recusa marcadores de incompletude. Nao usar os antigos exemplos sem esses argumentos como procedimento operacional.

O preflight `scripts/i262_preflight.py` verifica manifesto, Linux/amd64, espaco disponivel no caminho do pacote, Compose, imagem, ausencia de portas publicadas e nomes de volumes; na fase `after` verifica ainda existencia de volumes e redes. Exige revisao manual de permissoes, segredos, espaco no filesystem efetivo dos volumes, compatibilidade SQLite e proxy. Nao corrige infraestrutura. O manifesto deve ser autenticado por canal independente antes do uso; hashes isolados nao autenticam a origem.

Para uma atualizacao, interromper agendamentos, realizar backup coordenado e validar o conjunto antes de alterar referencias de imagem e configuracao. Verificar previamente versoes de esquemas e compatibilidade de dados. Um rollback apos migracao de estado requer restauracao coordenada validada em volumes novos e configuracao/segredos provisionados separadamente; somente trocar a imagem nao reverte migracoes. Validar este procedimento na infraestrutura de destino antes de opera-lo. Nao configurar agendamentos reais nesta etapa.

O smoke `artifacts/i262-linux-smoke-20261204-r01.txt` executou os controladores no Ubuntu 24.04, capturou e restaurou sete componentes e verificou tres SQLite. Em teste separado a instalacao restaurada iniciou pelo gate, painel e receptor ficaram saudaveis e autenticacao/escopo/consultas passaram. Prefixo nao sintetico explicitamente autorizado foi testado apenas em volumes sinteticos novos; ausencia de autorizacao e destinos preenchidos foram recusados. O preflight e o pacote ainda exigem validacao integral de permissoes e estados persistentes, e o procedimento de rollback ainda nao foi homologado ponta a ponta.

## I26.2 - verificacoes manuais obrigatorias na futura VPS

Antes de qualquer operacao, autenticar o manifesto por canal independente e conferir hashes, imagem e arquitetura; verificar Docker/Compose, ausencia de portas indevidas, rede e isolamento. Conferir identidades, UID/GID, permissoes POSIX e ancestrais dos volumes, custodia dos segredos sem revelar valores, capacidade e inodes no filesystem efetivo dos volumes e backups. Verificar versoes e compatibilidade dos tres SQLite e estados persistentes, integridade do conjunto de backup e recuperacao em volumes novos. Validar TLS, isolamento e cabecalhos do proxy, resolucao apos troca de endereco e monitoramento. Registrar responsavel, evidencias e resultado de cada item; pendencias impedem aprovacao. Essas verificacoes nao foram realizadas na VPS.

Em 05/12, o preflight da copia local retornou FAIL (1) no Windows, onde Linux e obrigatorio. O codigo atual retorna PENDENTE (2) apos verificacoes automaticas bem-sucedidas e nao oferece resultado global PASS. Homologacao do pacote, atualizacao e rollback permanecem pendentes; nao utilizar o pacote preliminar como aprovado.

## I26.2 - criterio de preflight e restauracao seguida de captura

O script retorna FAIL (1) em falha automatica e PENDENTE (2) quando as verificacoes automaticas passam; nao emite PASS global. A decisao operacional PASS e manual e documentada: requer resultado automatico sem falhas, todas as verificacoes manuais obrigatorias registradas como PASS, responsavel, data e identificacao do ambiente, manifesto e imagem autenticados. Falha em qualquer item resulta FAIL; evidencia faltante resulta PENDENTE. Essa decisao nao altera o codigo 2 do script nem equivale a aprovacao de producao.

A restauracao deixou de copiar o arquivo interno de metadados do bundle para o volume receiver; sua integridade continua verificada no bundle antes da copia. Isso permite nova captura dos volumes restaurados. Volumes restaurados por revisoes anteriores podem conter esse arquivo reservado e exigir procedimento de recuperacao proprio; nao remover arquivos ou marcadores sem analise.

## I26.2 - homologacao sintetica de 05/12/2026

A rodada `artifacts/i262-package-lab-20261205-r07.txt` usou os controladores e Compose da candidata, imagem r02 ja local, volumes novos e rede interna. Receptor, importacao, login, consultas, PDFs, captura e restauracao dos sete componentes e integridade de tres SQLite passaram. A aplicacao restaurada passou antes e depois de atualizar e reverter uma revisao operacional que adiciona apenas labels; a mesma imagem e os mesmos esquemas foram usados. O snapshot do painel foi comparado; na rodada complementar, integridade e contagens das tabelas dos tres SQLite permaneceram iguais. Nao houve teste de rollback entre versoes funcionais distintas nem prova de igualdade integral de todos os arquivos.

Uma primeira captura publicada retornou erro `getwd: no such file or directory` na etapa posterior; a causa nao foi determinada. Rodada posterior com servicos ativos capturou e retomou com sucesso. Um defeito separado impedia recaptura apos restauracao, pois metadados reservados eram copiados ao receiver; foi corrigido e verificado por teste sintetico, recaptura e segunda restauracao em novos volumes. A evidencia historica da falha e os volumes foram preservados.

A aprovacao do pacote e limitada ao laboratorio sintetico: o preflight global depende de verificacoes manuais na infraestrutura de destino. Proxy TLS real, permissao e capacidade efetivas, compatibilidade de estado e segredos continuam pendentes na futura VPS. A captura exige a mesma copia operacional para todos os processos cooperantes e nao impede intervencao administrativa externa. A imagem nao foi reconstruida.

## I26.2 - registro manual do preflight (revisao posterior)

O preflight atualizado aceita opcionalmente `--manual-review /CAMINHO/REGISTRO.json` apenas na fase `after`. O JSON deve conter `project`, `phase` (`after`), `manifest_sha256`, `reviewer`, `reviewed_at` e `checks`, com exatamente as chaves `manifest_authenticity`, `permissions`, `secrets`, `volume_capacity`, `sqlite_compatibility` e `proxy`; cada valor e `PASS`, `FAIL` ou `PENDENTE`. Registrar responsavel, data e evidencias externas para cada item, sem segredos ou dados pessoais. O hash do manifesto e o projeto devem corresponder a execucao; o registro e uma declaracao do operador, nao autenticacao automatica ou prova tecnica das verificacoes. Falhas automaticas ou registro invalido retornam 1; todos automaticos aprovados e algum item manual pendente retornam 2; todos automaticos e todas declaracoes manuais PASS retornam 0; qualquer declaracao manual FAIL retorna 1. Sem registro manual retorna 2. Proteger o registro e autenticar o manifesto por canal independente. Na futura VPS nenhum item manual foi avaliado. Esta secao substitui as afirmacoes anteriores de que nao existe codigo 0.

## I26.3.3-R - resultado parcial

Compose local 5.8.1 validou a mesclagem com override e os controles estaticos de portas, redes, privilegios e limites. Ensaio isolado com Traefik 3.7.13 demonstrou bloqueio de acesso direto ao backend a partir da rede frontal e descarte de cabecalhos falsificados; nao validou EasyPanel nem proxy real. Relatorio e manifesto: artifacts/i2633r-proxy-lab-20261205-r01/. O provisionador, a idempotencia, o tratamento de falha parcial e a homologacao integrada solicitados permanecem pendentes. A associacao segura do Traefik gerenciado a rede dedicada e sua identidade estavel tambem dependem de projeto e validacao. Sem autorizacao de implantacao.

## I26.3.3-R - continuacao de inventario

Adicionado controle preliminar de nomes de sete volumes e dois testes direcionados, ambos aprovados; o controle nao inspeciona volumes e nao constitui provisionador nem autorizacao de inicio. A implementacao operacional, idempotencia, seguranca do proxy com aplicacao real e homologacao integrada continuam pendentes. A r09 e o ID da imagem r02 foram verificados. Nenhum recurso de laboratorio foi criado nesta continuacao. Nao ha prontidao para VPS.

## I26.3.3-R1.1 - inventario parcial, sem provisionamento

`scripts/i263_bootstrap.py` implementa apenas inventario em modo somente leitura; retorna 2 apos confirmar dez volumes existentes vazios e imagem aprovada, e nao prepara volumes ou bancos. Em laboratorio sintetico exclusivo, dez volumes vazios passaram na inspecao; apos adicionar sentinela a panel, o controlador recusou e a sentinela permaneceu. Nenhum servico permanente foi iniciado. Dois testes unitarios de inventario passaram. Inicializacao dos tres bancos, bootstrap interativo, segredos e permiss?es efetivas permanecem pendentes; nao usar este controlador como procedimento operacional. A tarefa permanece incompleta.

## I26.3.3-R1 - continuacao parcial do inventario

O inventario de i263_bootstrap.py passou a conferir driver local, opcoes, labels de instalacao e componente e referencias de containers inclusive parados, e a usar volume-nocopy. Quatro testes unitarios passaram. Em r03, dez volumes exclusivos vazios passaram na inspecao; panel recebeu sentinela sintetica, recusa e preservacao foram verificadas. Cont?iner sintetico parado associado a custody tambem causou recusa. Os dez volumes e cont?iner parado foram preservados; nenhum servico da aplicacao iniciado. Provisionamento, credenciais, gate de instalacao nova, concessoes e homologacao integrada continuam pendentes. Nao usar para instalacao.
