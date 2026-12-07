# MVP-05B.15 — Checkpoint técnico de transporte SFTP

Registro documental de 25/11/2026. Este checkpoint consolida o estado informado
para o laboratório sintético SFTP e as evidências estáticas disponíveis no
repositório. Ele não autoriza nova execução, importação, produção ou uso do banco
Domínio.

## Objetivo e limites

O marco avaliou o transporte de arquivos sintéticos para o receptor SFTP e a
compatibilidade das permissões publicadas com a leitura pelo importador. Não
constitui homologação ponta a ponta do importador, painel, integração com o
Domínio ou produção.

As afirmações de execução abaixo são identificadas como **RELATO DO OPERADOR**;
as referências ao código e à configuração são **CONFIRMADO NO REPOSITÓRIO**.
Nenhum Docker, SSH, SFTP ou teste foi executado para produzir este documento.

## Ambiente e identidade do laboratório

**RELATO DO OPERADOR:** Windows 11 com Docker Desktop; contêiner SFTP original
`mvp05b15-20261124-r01-sftp-1`.

**CONFIRMADO NO REPOSITÓRIO:** a configuração do serviço `sftp` fixa a imagem
Linux AMD64 pelo Image ID
`sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c`, usa
`network_mode: none`, root filesystem somente leitura, `cap_drop: ALL`, sem
portas declaradas e monta o inbox e os subdiretórios de chaves somente nos
caminhos previstos. O serviço acrescenta somente `SETUID`, `SETGID` e
`SYS_CHROOT`; não usa modo privilegiado. Veja o
[Compose do laboratório](../../docker/mvp05b15-integrated/compose.yaml#L227) e o
[README de arquitetura e volumes](../../docker/mvp05b15-integrated/README.md#L44).

O modelo persistente documentado contém os volumes
`mvp05b15-20261124-r01-receiver` e `mvp05b15-20261124-r01-panel`. O volume
`mvp05b15-20261124-r01-sftp-keys-pending` é externo e separado; o README o
registra como pendente de inicialização. A configuração monta apenas o subpath
`inbox` do receiver no SFTP, e não concede ao SFTP acesso ao controle ou ao
SQLite. Esses nomes e mounts são configuração do repositório; seu estado atual
no daemon não foi consultado nesta atualização.

O laboratório histórico Host-Only A→B permanece congelado. A próxima rodada
planejada, `mvp05b16-win-sftp-r01`, deverá ser descartável e independente; não
reutilizar os recursos persistentes acima sem aprovação específica.

## Identidades e permissões

| Recurso | Estado documentado ou relatado |
| --- | --- |
| Conta SFTP | UID/GID `10003:10003`; grupo suplementar do serviço conforme Compose. |
| Importador | UID/GID `10002:10002`, grupo suplementar `10003`. |
| Inbox | `10002:10003`, modo `3730` (sticky e setgid); SFTP recebe apenas esse diretório. |
| Arquivo publicado | O operador relata modo `0640`, adequado à leitura pelo grupo do inbox. |
| Controle e painel | Controle `10002:10002`, modo `0700`; diretório do painel `10002:10001`, modo `0750`, conforme o contrato documentado. |
| Chroot | `/srv/sftp` e ancestrais `root:root`, modo `0755`; configuração sem shell interativo para a conta SFTP. |

Os valores e a separação entre serviços estão documentados em
[README, volumes e identidades](../../docker/mvp05b15-integrated/README.md#L44).
Os modos observados no ensaio desta rodada são relatos do operador, não uma
nova inspeção local.

## Autenticação e validação de host key

**CONFIRMADO NO REPOSITÓRIO:** a configuração SSH limita o usuário a
`internal-sftp`, usa a host key e o `AuthorizedKeysFile` dedicados, e desabilita
senha e canais interativos na configuração homologada. O cliente exige
`StrictHostKeyChecking=yes` e um arquivo `known_hosts` definido explicitamente;
no modo isolado também desabilita o arquivo global e o agente de chaves. Ver
[configuração do sender](../../src/integracao_bd_dominio/sync.py#L530) e
[testes do sender](../../tests/test_sync.py#L48).

**RELATO DO OPERADOR:** os ensaios SFTP anteriores aprovaram os casos positivos
e negativos, totalizando 13/13 PASS. Isso não comprova a execução do OpenSSH
nativo do Windows. A validação do cliente Windows e a inicialização do volume de
chaves sintéticas continuam pendentes; não se deve tratar a correção recente do
validador `awk` como aprovação do runtime na imagem.

## Ensaios de transferência

**RELATO DO OPERADOR:** os 13 casos do ensaio SFTP passaram: transferência e
metadados, confinamento ao chroot e ao inbox, proteção de controle e escrita na
raiz, rejeição de chave desconhecida/senha/keyboard-interactive/shell/PTY e
bloqueio de encaminhamentos TCP direto, TCP remoto e StreamLocal remoto. O
executor lista esses casos em
[mvp05b14-sftp-functional.ps1](../../scripts/mvp05b14-sftp-functional.ps1#L385);
os fixtures e critérios estão em
[test_mvp05b14_sftp_executor.ps1](../../tests/test_mvp05b14_sftp_executor.ps1#L1).
Os arquivos locais definem o procedimento e os cenários sintéticos, mas não
substituem os resultados da execução informados pelo operador.

O operador também relata que o envio original, sem ajuste, criou um arquivo
`0600`, que não atendia à leitura pelo importador; e que a sequência
`put → chmod 0640 → rename` publicou o arquivo com o modo esperado. O código
atual confirma essa ordem em
[sync.py](../../src/integracao_bd_dominio/sync.py#L513), e os testes conferem
as três linhas do batch em
[test_sync.py](../../tests/test_sync.py#L63) e
[test_lab_sender.py](../../tests/test_lab_sender.py#L270).

Na falha controlada de `chmod`, o operador relata que o batch foi interrompido,
o `.part` foi preservado e o nome definitivo não foi publicado. Esse
comportamento é uma evidência relatada do ensaio, não uma nova execução deste
checkpoint.

## Integridade e regressão

**RELATO DO OPERADOR:** o SHA-256 do arquivo enviado correspondeu ao arquivo
recebido na transferência aprovada. O valor hexadecimal observado não foi
fornecido para registro neste checkpoint; portanto, não se registra um digest
específico nem uma verificação criptográfica independente.

**RELATO DO OPERADOR:** a regressão direcionada foi executada com **98 testes
aprovados em 1,51 s**. Não foi repetida nesta tarefa, que autorizou somente
documentação. **CONFIRMADO NO REPOSITÓRIO:** os testes modificados verificam a
ordem `put`, `chmod 0640` e `rename`, além dos argumentos de host key e destino.

## Riscos, limites e continuidade

- A homologação relatada cobre um laboratório sintético isolado; não valida
  autenticação OpenSSH Windows nem conectividade Windows → SFTP.
- Não foi demonstrada nesta etapa a importação real do arquivo, a atualização do
  SQLite e a leitura pelo painel em fluxo ponta a ponta.
- O volume de chaves permanece pendente até uma inicialização sintética bem
  sucedida e conferida. A falha recente de validação de fingerprint precisa ser
  validada na imagem homologada antes de qualquer escrita persistente.
- Nenhum resultado deste checkpoint aprova uso de dados reais, conexão ao
  Sistema Domínio, produção ou agendamento.

Continuidade proposta, sujeita a autorizações separadas: (1) validar a correção
da fingerprint na imagem sem montar volumes persistentes; (2) revalidar imagem,
volume vazio e isolamento; (3) solicitar autorização específica para inicializar
as chaves sintéticas; (4) em rodada nova `mvp05b16-win-sftp-r01`, homologar o
cliente OpenSSH Windows e avançar separadamente para transferência, importação e
painel. Qualquer divergência deve interromper a etapa e preservar evidências.

Referências de marcos anteriores: [runbook MVP-05B.13](mvp-05b-build-offline-runbook.md),
[evidências MVP-05B.13](mvp-05b-homologacao-evidencias.md),
[plano WSL2](mvp-05b4-plano-provisionamento-wsl2.md) e
[arquitetura integrada MVP-05B.15.1](../../docker/mvp05b15-integrated/README.md).
