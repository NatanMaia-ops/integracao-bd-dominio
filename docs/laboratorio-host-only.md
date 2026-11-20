# H.11.9-C — Ensaio sintético Host-Only

O ensaio manual informado usou Windows 11 no host, Ubuntu Server 24.04.5 em
VirtualBox e SFTP pela rede Host-Only. O executor desta etapa reproduz a
sequência funcional com `192.168.56.20:22`, conta `ibd-sftp` e destino
`/incoming` no chroot. Esses valores são fixos. O perfil originalmente
planejado continua descrito no [roteiro do laboratório isolado](ensaio-sincronizacao-sintetica.md).

## Homologação sintética concluída em 20/11/2026

Os ciclos sintéticos Host-Only A → B foram homologados em 20/11/2026. O
ensaio está **concluído e congelado**. As autorizações anteriores de
`send` e `receive` foram consumidas. Preserve o estado e os artefatos
existentes. Os comandos deste guia são exemplos para um novo laboratório
descartável e não autorizam repetir operações no ambiente homologado.

| Ciclo | UUID | SHA-256 | Importação aprovada |
|---|---|---|---|
| A | `a6f87ccf-bc8e-4bfe-ae70-b98fbe22a548` | `f8c37f0605b8f3da2caa90d4ccc99ea49460b6df081f0717e5dca07b9f8916bd` | 1 empresa e 1 funcionário |
| B | `f0e7146c-7e38-456c-a46a-cf4595320f81` | `23eaa997eb7afebac03db13db5da3de25ec6c90d0bdb9d2f913eec34df2ec4de` | 1 empresa e 2 funcionários |

Nas evidências informadas, a verificação de integridade do SQLite retornou
`ok`. B permaneceu como snapshot corrente, com três registros persistidos.
O histórico de incidentes estava íntegro, na versão 2, com zero incidentes.
Os snapshots A e B foram preservados e verificados por SHA-256. Nenhuma
reimportação foi reportada.

## Pré-condições exclusivas de um novo laboratório descartável

- Obtenha nova autorização específica para `send` e `receive`. Use uma
  nova identidade de execução dedicada e estados novos no emissor e no
  receptor, incluindo raiz Windows, inbox, SQLite e histórico de
  incidentes separados dos do ensaio congelado.
  Confirme no host que a rota para `192.168.56.20` usa a interface Host-Only
  esperada. Na VM, confira o adaptador e a ausência de interfaces externas,
  regras de encaminhamento ou compartilhamento com a rede do cliente.
  Host-Only permite comunicação com o host e não equivale à rede interna
  exclusiva entre duas VMs.
- Confirme pelo console do Ubuntu a chave pública usada pelo `sshd`.
  Cadastre-a como `192.168.56.20` em um `known_hosts` dedicado. Use apenas
  a chave ED25519 desta conta de laboratório, com ACL restrita. O processo
  roda em lote, com host key obrigatória, sem agente ou configuração SSH
  externa. O executor valida os binários OpenSSH de sistema com as mesmas
  guardas do sender original. Informe os dois SHA-256 aprovados para
  esta instalação.
- Use uma raiz Windows local nova e privada fora do Git. Crie `out`,
  `evidence` e `ssh`, com `ssh/id_ed25519` e `ssh/known_hosts`.
  Confira também as ACLs efetivas do checkout, ambiente Python, raiz do
  ensaio e ancestrais. `--reviewed` e `--windows-acls-reviewed` declaram
  as revisões do operador. Elas não consultam a topologia nem medem as
  ACLs da raiz do ensaio automaticamente.
- Identifique o caminho físico correspondente a `/incoming` no chroot.
  Use somente um inbox de ensaio sem snapshots finais anteriores, com
  as identidades e permissões aceitas pelo receptor. Se houver modo
  compartilhado, configure as variáveis `IBD_INBOX_SENDER_UID`,
  `IBD_INBOX_SHARED_GID` e `IBD_RECEIVER_STATE_DIR` da VM. Provisione o
  histórico de incidentes pelo comando abaixo apenas se for um estado
  de laboratório novo. Preserve o histórico existente.
- Use um diretório novo, privado ao importador, para `host-only.sqlite3`
  e mantenha `IBD_SQLITE_READ_GID` ausente nesse processo. Suspenda as
  automações que utilizem esse inbox ou SQLite durante a conferência.
  Nenhuma variável `IBD_DB_*` deve estar presente nas duas sessões.

## Exemplos de execução para um novo laboratório descartável

Use estes exemplos somente após autorização específica para o novo ensaio.
Execute a partir do checkout revisado, com o Python do projeto. As variáveis
representam caminhos locais e hashes aprovados para a nova instalação.
Nenhum valor de chave privada é passado pelo terminal.

```powershell
python -B -m scripts.lab_host_only send --lab-root $RaizEnsaio --cycle A --reviewed --windows-acls-reviewed --ssh-sha256 $ShaSsh --sftp-sha256 $ShaSftp
```

No Ubuntu, use o caminho físico confirmado na variável `$INBOX` e um
diretório privado novo em `$DB_DIR`. Os UUIDs vêm do JSON de saída do
sender. Antes de importar, confira o SHA-256 do arquivo final recebido
contra o reportado pelo sender.

```sh
# Apenas se o histórico desse inbox ainda precisar de provisionamento.
python -B -m integracao_bd_dominio.maintenance init-incidents --inbox "$INBOX"

python -B -m scripts.lab_host_only receive --inbox "$INBOX" \
    --db-directory "$DB_DIR" --cycle A --snapshot-id "$UUID_A" --reviewed
```

Aceite A quando houver uma importação, uma empresa e o funcionário
`[10]`. A reexecução já é feita pelo comando e deve importar zero
snapshots com o mesmo UUID, `imported_at` e conteúdo no SQLite.

Depois de aceitar A, execute o mesmo comando Windows com `--cycle B`,
na mesma raiz. Preserve o arquivo final de A no inbox e compare o
SHA-256 também para B:

```sh
python -B -m scripts.lab_host_only receive --inbox "$INBOX" \
    --db-directory "$DB_DIR" --cycle B --snapshot-id "$UUID_B" \
    --previous-id "$UUID_A" --reviewed
```

Aceite B quando houver uma nova importação, o UUID for diferente de A,
e o SQLite contiver uma empresa e os funcionários `[10, 11]`. A
reexecução deve importar zero snapshots e preservar o estado de B.
Os JSONs de saída apresentam UUID, contagens e horário de importação
para comparação. O receptor aplica o contrato SQLite real.

## Publicação, falhas e alcance

O SFTP publica `<UUID>.snapshot.json.part` e só pede `rename` para o
nome final depois que o `put` conclui. O receptor ignora `.part`.
Em um novo ensaio autorizado, confirme que o servidor negocia
`posix-rename@openssh.com` e que o arquivo final tem o proprietário,
grupo e modo aceitos pelo receptor. Os testes locais simularam a
transferência e não comprovaram a atomicidade no servidor.

Cada ciclo tem uma única tentativa por raiz. A evidência da tentativa é
gravada antes da chamada SFTP. Se houver falha ou resultado ambíguo,
preserve a evidência, o arquivo local, o `.part` e o final remoto.
Compare o UUID e o SHA-256 no inbox e o UUID aplicado no SQLite.
O executor não libera novo envio automaticamente. Não remova a trava
ou os marcadores para forçar uma repetição. Após reconciliar, planeje
uma nova rodada somente com autorização específica, nova identidade e
estado de laboratório separado.

A homologação concluída cobre a sequência funcional sintética Host-Only
no laboratório informado. Os testes locais também exercitaram o transporte
simulado, o receptor e o SQLite. A integração com o banco real do Sistema
Domínio e a operação em produção permanecem fora dessa homologação. O sender
operacional remoto continua bloqueado.

A homologação integral do roteiro original ainda exige rede interna entre
duas VMs, verificação das identidades e permissões POSIX, ensaio conectado
com OpenSSH, falhas e reconciliação. A janela diária UTC e os agendamentos
também pertencem ao roteiro original.
