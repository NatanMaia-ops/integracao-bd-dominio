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
