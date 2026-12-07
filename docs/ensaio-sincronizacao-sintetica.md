# Sincronização diária sintética — 11.9-A3 a 11.9-A7

## Preparação futura

Use duas VMs descartáveis novas, uma Windows com Python 3.12 e o cliente
OpenSSH do sistema e outra Ubuntu com OpenSSH Server e systemd. Conecte-as
por uma rede virtual privada sem gateway, sem roteamento para o cliente
ou a VPS e sem NAT. Preserve as VMs, discos e snapshots H.25/H.27.

- O único destino compilado no executor é `192.168.253.20:2222`, com conta
  `ibd-sftp-lab` confinada a SFTP e destino `/inbox` no chroot. Configure
  esse IP na VM Ubuntu somente depois de verificar que a rede isolada foi
  montada. Alteração de destino exige revisão do código e dos testes.
- Instale o projeto no ambiente Python das duas VMs a partir da versão
  revisada. Use uma conta Windows de laboratório sem acesso a credenciais
  operacionais. Nenhuma variável com prefixo `IBD_DB_` deve estar presente.
  As variáveis do sender operacional não configuram este executor.
- Crie um diretório absoluto privado fora do repositório, por exemplo
  `C:\IBD-Lab\119-A3\execucao-01`, com subdiretórios `out`, `ssh` e
  `evidence`. Use um volume fixo local, sem UNC, unidade mapeada, `SUBST`,
  aliases ou pontos de redirecionamento. O executor consulta o mapeamento
  e o tipo do volume antes de caminhar pelos ancestrais.
- **Pré-condição Windows:** uma pessoa autorizada deve revisar o acesso
  efetivo, considerando grupos e herança. Para isso, registre a revisão
  das ACLs com `Get-Acl -LiteralPath <caminho>` na raiz, em cada ancestral,
  em `out`, `ssh`, `evidence`, nos arquivos existentes, no clone, no
  ambiente Python e no diretório do OpenSSH. Confirme que terceiros não
  conseguem escrever, excluir ou substituir essas entradas, que a
  chave só é legível pelas identidades autorizadas e que a própria conta
  da tarefa pode gravar somente no estado do ensaio, com apenas leitura
  do código e dos binários. Confira com uma identidade local não
  autorizada. Registre quem revisou, a data e a VM, sem copiar chaves.
  `--windows-acls-reviewed` é o aceite explícito dessa verificação pelo
  operador. O executor não calcula acesso efetivo de ACLs.
- Em Windows com Python de 64 bits, o executor consulta o diretório
  do sistema pela API Windows. Use apenas a instalação OpenSSH
  distribuída para a imagem aprovada. Obtenha separadamente os SHA-256
  de `ssh.exe` e `sftp.exe` de uma referência confiável, como uma
  imagem de instalação validada por administrador, e mantenha-os nos
  argumentos aprovados da execução. Não aprove uma substituição
  recalculando os hashes a partir da instalação suspeita. Uma atualização
  legítima requer nova revisão. Reavalie os hashes, a versão, o catálogo
  e as ACLs **dentro da futura VM Windows**. Os hashes observados na A6
  pertencem ao host inspecionado e não foram aprovados para o ensaio.
  O processo filho recebe ambiente e diretório de trabalho controlados.
- Para os dois executáveis em `System32\OpenSSH`, o executor exige
  caminho canônico sem redirecionamento, identidade de arquivo estável
  e catálogo registrado validado offline. Ele enumera todos os hard
  links. Os alternativos só passam se tiverem a mesma identidade e
  estiverem no componente OpenSSH esperado de `WinSxS`. A verificação
  exige ACLs do sistema sem capacidade de alteração por identidades
  não confiáveis nos arquivos e ancestrais, incluindo o caminho
  alternativo. Catálogo inválido, ACL inconclusiva ou link inesperado
  bloqueiam a execução. A validação do catálogo usa o estado local,
  sem consulta de revogação online. Chave privada, `known_hosts`,
  snapshots, evidências e estado mantêm a regra de link único.
  A proteção pressupõe a integridade do Windows, do Python, do
  código aprovado e da origem dos hashes.
  No POSIX, utilize o OpenSSH de `/usr/bin` e um volume local controlado.
- Coloque somente a chave de laboratório em `ssh/id_ed25519` e registre
  `[192.168.253.20]:2222` em `ssh/known_hosts`. Confirme a impressão
  digital da host key pelo console da VM Linux antes de cadastrá-la.
  O processo é não interativo, ignora a configuração local e global do
  SSH, desabilita o agente e exige a host key cadastrada. Prepare uma
  identidade dedicada que possa ser usada em lote e retire sua autorização
  ao encerrar o ensaio. Mantenha os arquivos fora do Git.
- Na VM Ubuntu, siga as ACLs e o layout em [Operação diária](operacao-diaria.md)
  com os UIDs 10002 (importador), 10003 (SFTP, nome `ibd-sftp-lab` neste
  ensaio) e 10001 (painel). Use a VM e seus diretórios exclusivos. Mantenha
  o chroot sob controle de root, o inbox compartilhado com o importador
  e o controle do receptor privado, no mesmo sistema de arquivos do inbox.
  Aplique `IBD_SQLITE_READ_GID=10001` só no importador, concedendo ao
  painel apenas leitura do SQLite e travessia do diretório.

Exemplos para revisão antes de executar, como importador da VM Linux
e usando o Python do ambiente já instalado:

```sh
export IBD_INBOX_SENDER_UID=10003 IBD_INBOX_SHARED_GID=10003
export IBD_RECEIVER_STATE_DIR=/srv/ibd-a3/receiver IBD_SQLITE_READ_GID=10001
python -B -m integracao_bd_dominio.maintenance init-incidents --inbox /srv/ibd-a3/sftp/inbox
python -B -m integracao_bd_dominio.sync --inbox /srv/ibd-a3/sftp/inbox --database /srv/ibd-a3/panel/painel.sqlite3
```

Execute `init-incidents` apenas na instalação nova do ensaio. Confira
`incidents.sqlite3` e `incidents.initialized` privados no diretório de
controle. No painel, use `IBD_WEB_DATA_MODE=persistent` e
`IBD_SQLITE_PATH=/srv/ibd-a3/panel/painel.sqlite3` com a autenticação
sintética descrita no guia de operação. Acesse-o localmente.

## Execução futura e critérios de aceite

Somente após o ensaio manual, configure no Task Scheduler de laboratório o executável absoluto do
ambiente virtual como programa, o diretório absoluto do clone como
**Iniciar em** e os argumentos abaixo. Execute em nome da conta Windows
dedicada, com **não iniciar uma nova instância** e acesso aos diretórios
privados. Configure dois disparos em datas UTC sucessivas, convertendo-os
para o horário local, e retenha os códigos de saída das execuções.
O segundo disparo usa `--cycle B` e o mesmo diretório de saída do primeiro.
Agende a CLI do receptor em um timer systemd separado na VM isolada,
com as variáveis acima e intervalo suficiente para conferir hash e
permissões no inbox antes de importar.

```powershell
& 'C:\IBD-Lab\clone\.venv\Scripts\python.exe' -B 'C:\IBD-Lab\clone\scripts\lab_sender.py' --lab-root 'C:\IBD-Lab\119-A3\execucao-01' --host 192.168.253.20 --cycle A --windows-acls-reviewed --ssh-sha256 $SshSha256Aprovado --sftp-sha256 $SftpSha256Aprovado
```

| Cenário | Evidência e aceite |
|---|---|
| Carga A | Saída 0, evento `sent` e UUID/SHA-256 iguais ao arquivo recebido. O inbox contém o arquivo final em `0640` com grupo correto, o receptor importa uma vez e o SQLite registra o UUID de A. O painel autenticado exibe a empresa fictícia A e seu ASO a vencer. |
| Nova invocação no mesmo dia UTC | Evento `already_sent`, saída 0 e nenhuma transferência adicional. |
| Carga B com falha controlada | No próximo dia UTC, indisponibilize temporariamente apenas o serviço SFTP isolado com autorização do laboratório. Exija saída 1, evento `attempt` para B sem `sent` e A ainda aplicado. A evidência deve estar preservada no remetente. |
| Reenvio de B | Restabeleça o serviço de laboratório, confirme a ausência da publicação pelo procedimento abaixo e acrescente `--retry-confirmed-absent UUID` apenas à execução manual. Exija `retry: true` e o mesmo UUID e SHA-256 da primeira tentativa de B. O UUID de B deve diferir de A. O painel exibe a empresa fictícia B e o ASO vencido do funcionário afastado. |
| Reexecução do receptor | Uma execução posterior importa zero snapshots novos. UUID e horário de importação permanecem iguais e o painel continua em B. |
| Falha ou rejeição do receptor | Com A aplicado, confirme no ensaio futuro que a falha ou rejeição controlada preserva A. Registre código de saída, status, total de rejeições e UUID realmente aplicado. Alguns arquivos rejeitados são tratados individualmente, por isso um código 0 sozinho não comprova sucesso. |

Registre saída e tempo de cada tarefa, UUID, horários UTC, SHA-256 e
estado do painel. Use `sha256sum -- <arquivo-final>` no Linux antes de
consumir o arquivo e confira em SQLite `mode=ro` somente as colunas
`snapshot_id`, `generated_at` e `imported_at` de `snapshot_meta`.
Confronte o UUID, a idade e a empresa exibida. `/health` e os arquivos de
status, isoladamente, não provam que a carga esperada chegou ao painel.
O executor só publica evidências locais do lado remetente.

As evidências JSON em `evidence` têm ciclo, UUID, geração UTC e SHA-256.
São gravadas antes da primeira tentativa, juntamente com
`evidence/transfer.pending.json`. O arquivo original é validado e o
transporte recebe uma cópia privada dos mesmos bytes. No Windows, o
arquivo dessa cópia permanece aberto sem compartilhamento de escrita
ou exclusão durante a transferência. No POSIX, a proteção da cópia
depende das permissões do diretório e do isolamento da identidade.
Uma carga pendente exige reconciliação; o reenvio autorizado tem
precedência sobre `--cycle`, inclusive após mudar
de dia UTC. Confira o campo `cycle` efetivamente enviado. Se A for
reenviada ou confirmada no dia reservado a B, reprograme B para o próximo
dia UTC, pois a confirmação de A registra sucesso no dia da execução.
Uma tentativa
pendente sem arquivo ou evidência correspondente requer investigação
com o estado preservado. O hash liga bytes e UUID, sob a premissa de
controle exclusivo da conta do laboratório sobre o diretório. Ele não
é prova criptográfica de autoria.

Para comprovar a passagem UTC do agendamento real, mantenha o mesmo
diretório e faça os disparos em duas datas UTC consecutivas, inclusive
antes/depois de 00:00 UTC com margem para completar A. Os testes offline
simulam a passagem de data em memória. Duas execuções com diretórios
independentes no mesmo dia exercitam o transporte duas vezes, mas não a
regra diária. Mantenha o relógio do sistema intacto.

## Recuperação

1. Suspenda disparos e preserve `sender.status.json`, trava, snapshot
   local, evidência, marcador pendente, arquivo final remoto e `.part`
   remanescente. Confira o inbox, a quarentena, as evidências do receptor
   e o UUID aplicado. Um `.part` é evidência de envio incompleto.
2. Se o arquivo final estiver confirmado pelo UUID e SHA-256, ou se
   houver evidência preservada que comprove publicação e aplicação
   daquela carga, use `--confirm-delivered UUID` uma única vez. A ação
   marca o estado local como reconciliado sem iniciar o OpenSSH.
3. Se o operador comprovar que a publicação final não ocorreu, use
   `--retry-confirmed-absent UUID` uma única vez, com o mesmo diretório.
   Se houver `.part` prévio, preserve-o para inspeção antes de reexecutar.
   Se houver divergência ou dúvida, mantenha o bloqueio. As opções
   registram a decisão do operador e não consultam o servidor.
4. Em caso de trava órfã, o executor não a remove. Com os disparos
   suspensos, confirme PID, host, horário e que nem Python nem os
   filhos SFTP/SSH relacionados continuam ativos. PID isolado pode
   ter sido reutilizado. Preserve uma cópia da trava e, somente após
   confirmar ausência de execução, mova-a para um nome de evidência
   distinto fora do nome ativo. Repita a reconciliação antes de operar.
5. Se o status sumir com evidências existentes, mantenha o bloqueio,
   preserve os vestígios e restaure somente um estado conhecido após
   reconciliação humana. O executor não recria o status nesse caso.

## Limites

- O ensaio futuro precisa confirmar o OpenSSH Windows, a chave, o modo
  recebido e a extensão `posix-rename@openssh.com`. Idempotência do
  SQLite protege a importação, sem garantir publicação SFTP única.
- A exclusão simultânea de todos os vestígios locais é indistinguível
  de um diretório novo. A proteção pressupõe contas e ACLs verificadas.
  A persistência após perda de energia, a confiança dos binários após
  a revisão e a leitura dos mesmos bytes no servidor exigem evidências
  da VM real. Não reutilize a conta da tarefa para outros processos.
- Antes de configurar os timers, valide manualmente a rede isolada, a
  autenticação, os modos POSIX, a separação das contas, o histórico v2
  e a leitura do painel. Se o ensaio falhar, suspenda os disparos do
  laboratório, preserve o último conjunto válido e as evidências e
  revogue a chave de laboratório quando o ensaio terminar. Limite a
  limpeza às VMs e aos diretórios descartáveis criados para esta rodada.
- As validações A5–A7 são offline. A interoperabilidade SFTP, os agendamentos
  e a operação com dados reais permanecem pendentes.

## Variante local Windows 11 + WSL2/Ubuntu — planejamento, não provisionada

Esta variante é uma alternativa documental ao uso das duas VMs descartáveis.
Ela não substitui a receita de VMs acima, não reutiliza o laboratório
Host-Only A→B congelado e não está autorizada para provisionamento, conexão ou
ensaio. Nenhum dos caminhos abaixo foi criado ou inspecionado nesta etapa.

### Fluxo e componentes

Fluxo pretendido: **Windows → executor sintético → SFTP local → WSL2/Ubuntu →
inbox exclusiva → importador v2 → SQLite sintético → painel**.

| Componente | Situação documental | Limite desta variante |
|---|---|---|
| Executor e fixture sintética | Código de laboratório existente no checkout | O sender permite selecionar explicitamente `192.168.253.20` ou `127.0.0.1`; ambos mantêm porta 2222, usuário `ibd-sftp-lab` e `/inbox`. A entrada localhost é somente capacidade de código: encaminhamento e isolamento WSL ainda não foram comprovados e isso não autoriza conexão; não há overrides nem fallback.
| Transporte e publicação `.part` → rename | Implementados no transporte de laboratório | Autenticação, host key, extensão de rename e modo recebido precisam ser comprovados contra a instância WSL específica. |
| Ubuntu/WSL2 e servidor SFTP | Não verificados nem provisionados para esta rodada | Distribuição, modo de rede, serviço, listener e identidade do servidor são PENDENTES. |
| Inbox, controle/histórico v2 e SQLite | Requisitos do receptor documentados; estado exclusivo desta rodada não existe ou não foi verificado | Devem ser novos, separados dos laboratórios históricos e provisionados apenas após autorização própria. |
| Importador e painel | CLI do importador e painel existentes no projeto | Dependências, identidades, leitura do SQLite e execução local nesta distribuição ainda precisam de pré-verificação. |

WSL2 não equivale automaticamente a uma VM sem gateway, NAT ou rota externa.
O modo de rede e as versões podem permitir comunicação entre Windows e Linux,
e também caminhos para outras redes; a conectividade efetiva deve ser observada
antes de qualquer serviço ser iniciado. Não presumir loopback compartilhado,
endereço estável, isolamento por firewall ou ausência de listeners externos.
O serviço SFTP futuro deve aceitar conexões somente pela interface/endereço
local aprovados para a demonstração. A interface, o vínculo do listener, as
rotas e as regras efetivas de firewall precisam demonstrar que não há exposição
à LAN, Internet ou redes do cliente. Se isso não puder ser provado, interromper.

### Garantias comparadas com a variante de VMs

| Estado | Controles e limites |
|---|---|
| **Mantidos como requisitos** | Fixture exclusivamente sintética; contrato JSON v1; UUID/SHA-256 antes do envio; uma tentativa sem retry automático; publicação temporária seguida de rename; verificação estrita de host key; separação SFTP/importador/painel; inbox e controle v2 separados, controle privado; validação do arquivo recebido e do SQLite; reconciliação humana antes de qualquer repetição. Esses são requisitos do roteiro/código, não resultados desta rodada. |
| **Reduzidos em relação a duas VMs isoladas** | Fronteira de isolamento: Windows e WSL2 compartilham o mesmo computador e podem ter caminhos de integração. O host Windows/admin pode acessar o ambiente WSL; uma falha do host pode afetar ambos. A topologia de rede WSL pode incluir NAT, gateway ou alcance externo. Portanto, a separação física entre remetente e receptor e o isolamento sem gateway da variante original não são herdados. |
| **Ainda não demonstrados** | Modo e topologia de rede; alcance exclusivo do destino compilado pelo executor; ausência de listener externo; identidades e grupos efetivos; ACL NTFS e permissões POSIX nos ancestrais; filesystem Linux e modo recebido 0640; host key/binários aprovados; extensão de rename; integridade/exclusividade do novo par v2; ausência de concorrência; fluxo completo até painel. |

O PASS histórico do laboratório A→B demonstra somente aquela configuração e
identidades. Ele não comprova a topologia WSL, ACLs deste host, host key do WSL,
permissões DrvFs/Linux nem os caminhos propostos aqui; esse laboratório
permanece congelado e fora do escopo de inspeção e uso.

### Identidades, arquivos e permissões

Manter identidades distintas para: (1) usuário SFTP, que grava apenas no inbox;
(2) usuário importador, que lê o inbox e escreve controle, quarentena e SQLite;
e (3) usuário do painel, que tem leitura do SQLite sem escrita no inbox ou no
controle. Reutilizar a matriz e as guardas de `Permissões da recepção SFTP` em
[operação diária](operacao-diaria.md): importador UID 10002, SFTP UID 10003,
painel UID 10001; inbox com proprietário/grupo e modo aprovados pelo receptor
(3770 ou 3730 conforme a política validada), arquivos recebidos 0640, controle
privado 0700 e SQLite 0600, ou 0640 apenas sob a política de grupo de leitura
já documentada. Esses números são requisitos-alvo existentes, não evidência de
que as contas/grupos existam no WSL. O UID SFTP deve diferir do importador; o
GID compartilhado precisa ser válido, distinto do GID primário do importador e
do GID de leitura SQLite, com associação mínima necessária. O controle v2 fica
fora do inbox, inacessível à conta SFTP e no mesmo sistema de arquivos do inbox,
conforme a validação do receptor. O SQLite fica em caminho separado do inbox e
do controle; o painel recebe somente leitura e travessia dos ancestrais.

Manter a origem, chave/known_hosts e evidências do executor em diretório NTFS
privado, com ACLs efetivas conferidas em todos os ancestrais. Manter inbox,
controle, histórico e SQLite no filesystem Linux da distribuição, não em
`/mnt/c`/DrvFs: a tradução de proprietário, grupo, modos POSIX e ACLs entre
NTFS e Linux pode depender das opções de montagem e não deve ser tratada como
equivalência comprovada. Também verificar acesso cruzado Windows↔WSL, links,
hard links, pontos de montagem e ancestrais. ACL NTFS e permissões POSIX são
controles distintos; uma não substitui a auditoria da outra. Não criar nem
alterar contas, grupos ou permissões nesta etapa.

### Identificadores e caminhos propostos (não criados)

Substituir `<run-id>` por um identificador novo e exclusivo somente após
aprovação do provisionamento. Não apontar nenhum caminho ao laboratório A→B,
`a34-p1`, D39-A, D46, AUD-09 ou outros estados existentes.

| Recurso | Caminho proposto | Separação exigida |
|---|---|---|
| Origem sintética Windows | `C:\IBD-Lab\mvp-05b-wsl2\<run-id>\source` | Dados exclusivamente fictícios; fora do checkout e dos estados históricos. |
| Evidências do executor Windows | `C:\IBD-Lab\mvp-05b-wsl2\<run-id>\evidence` | ACL privada; UUID, `generated_at`, destino e SHA-256 antes de tentativa. |
| Inbox SFTP Linux | `/srv/ibd-mvp05b/<run-id>/inbox` | Único destino gravável pela conta SFTP; inbox vazio no início. |
| Controle e histórico v2 | `/srv/ibd-mvp05b/<run-id>/control` | Diretório privado do importador, fora do inbox, no mesmo filesystem Linux que o inbox; par `incidents.sqlite3`/`incidents.initialized` íntegro e exclusivo. |
| SQLite do painel | `/var/lib/ibd-mvp05b/<run-id>/panel/painel.sqlite3` | Separado do inbox e controle; gravação pelo importador, leitura pelo painel conforme GID aprovado. |
| Logs/evidências Linux | `/var/lib/ibd-mvp05b/<run-id>/evidence` | Acesso restrito; não incluir conteúdo do snapshot, credenciais ou chaves. |

Os caminhos são apenas uma proposta de separação. A viabilidade de ancestrais,
montagens, espaço, propriedade e mesmo filesystem para inbox/controle precisa
ser verificada pelo operador antes da autorização. Não criar arquivos de
marcador artificialmente: inicialização do histórico só pode seguir o comando
oficial para estado novo e vazio, após reconciliação de vestígios.

### Checklist somente leitura antes de pedir provisionamento

Registrar cada item como **PASS**, **FAIL** ou **PENDENTE**, com evidência,
data e responsável. Não inferir PASS de configuração desejada ou de evidência
do laboratório A→B.

1. **WSL:** saída de `wsl --status` e `wsl --list --verbose`; distribuição e
   versão exatas; modo de rede realmente ativo e configuração efetiva. Não
   alterar `.wslconfig` nem atualizar a distribuição nesta fase.
2. **Rede e exposição:** inventário de `ip -br addr`, `ip route`, `ip -6 route`,
   `ss -lntup` e encaminhamento IPv4/IPv6; listeners e firewall Windows/Linux.
   Confirmar os caminhos possíveis entre host, WSL e redes externas, sem abrir
   sockets nem testar conexão. Qualquer rota/listener não explicado é bloqueio.
3. **Identidades:** `whoami`/`id`, UID/GID e grupos Linux; identidade Windows
   efetiva do executor; contas SFTP/importador/painel existentes ou pendentes.
   Confirmar separação e não reutilização de identidades históricas.
4. **Armazenamento e permissões:** `findmnt`, `stat`, `namei -l` e, quando
   disponível, `getfacl` nos caminhos propostos e ancestrais; no Windows,
   `Get-Acl` nos diretórios de origem/evidências e ancestrais. Confirmar
   filesystem Linux para inbox/controle/SQLite, travessia mínima, donos, grupos,
   modos, ACLs e ausência de links ou montagens inesperadas. Como os diretórios
   novos não existem, este item permanece PENDENTE até uma etapa autorizada.
5. **Serviços:** identificar somente por leitura a disponibilidade/configuração
   do OpenSSH Server, importador e painel. Registrar se existem e se estão
   ativos; não iniciá-los. Qualquer instalação ou alteração global requer outra
   autorização.
6. **Identidade SFTP:** referência confiável da host key obtida pelo console
   local da distribuição; `known_hosts` dedicado com host/porta exatos; hashes
   aprovados de `ssh.exe`/`sftp.exe` e identidade do executor. Os hashes
   históricos de outro host/imagem não aprovam automaticamente os binários
   deste Windows nem a host key WSL. Não usar `ssh-keyscan` como confiança.
7. **Importador v2:** confirmar por procedimento somente leitura que o novo
   inbox está vazio e sem `.part`, que controle e SQLite não têm estado
   anterior, que não há auxiliares/journals incompatíveis, que par v2 é íntegro,
   compatível e único, e que nenhum importador/manutenção concorrente atua.
   Se ainda não provisionado, marcar PENDENTE; não abrir SQLite histórico.
8. **Exclusividade e evidências:** comprovar inexistência de processos/serviços
   concorrentes e de outra rodada usando os mesmos caminhos. Definir preservação
   de UUID, `generated_at`, SHA-256, resultado de publicação, modo recebido,
   UUID importado e integridade SQLite sem guardar dados pessoais.

Se um comando exigir elevação, credencial, mudança de configuração ou acesso a
outro ambiente, o operador deve interromper e solicitar autorização específica;
não contornar permissões nem registrar segredos.

### Portões de aceite e recuperação

- **GO para provisionamento local:** todos os itens de rede/exposição, identidade,
  filesystem, ACL/ancestrais e separação de estados têm evidência PASS; caminhos
  exclusivos foram reservados; autorizações de provisionamento Windows/Linux
  estão explícitas. PENDENTE em qualquer controle crítico significa NO-GO.
- **GO para conexão SFTP sintética:** provisionamento revisado; destino fixo do
  executor demonstravelmente alcança apenas o listener local aprovado (ou uma
  mudança de destino passou por revisão e autorização própria); host key e
  binários correspondem a referências aprovadas; listener não é acessível por
  redes externas; pré-condições do inbox e ACLs estão PASS. Uma conexão exige
  autorização separada.
- **GO para importação sintética:** uma publicação única foi reconciliada por
  UUID/SHA-256; arquivo final é regular, link único, modo/grupo esperados e sem
  `.part`; identidade e exclusividade do importador, controle v2 e SQLite foram
  verificados. Importar requer autorização separada e não admite retry
  automático.
- **PASS do ensaio integrado:** painel apresenta a carga sintética esperada após
  importação; UUID e SHA-256 coincidem entre emissor e inbox; SQLite passa
  integridade e contém o UUID aplicado; idempotência, falhas e recuperação
  seguem o roteiro sem repetição cega. Este resultado comprova apenas esta
  rodada local sintética.

Em interrupção ou resultado incerto, suspender novas tentativas, preservar
tentativa/evidências, `.part`, arquivo final, inbox, controle, histórico e SQLite;
reconciliar UUID/SHA-256 e estado do importador com revisão humana antes de
qualquer escrita subsequente. Não apagar/recriar o estado, não restaurar sobre
arquivo em uso e não repetir automaticamente. O histórico Host-Only A→B
congelado não é alvo de inspeção, limpeza, cópia ou recuperação nesta variante.

Mesmo com PASS local, ficam pendentes para produção a topologia e governança
final, contas/privilégios reais, custódia/rotação de credenciais, driver e
SQL Anywhere nativos, decisões funcionais, retenção/backup/monitoramento,
disponibilidade e recuperação operacional. WSL2 local não homologa essas
condições nem substitui uma arquitetura de implantação aprovada.
