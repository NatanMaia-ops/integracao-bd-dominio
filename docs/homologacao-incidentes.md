# Homologação sintética do histórico de incidentes

## Encerramento documental — Marco 11.8-H.25

### Evidências observadas

- Ambiente: VM descartável `IBD-H25-LAB`, Ubuntu Server 24.04.5 LTS, em QEMU/KVM.
- Versões registradas no ambiente: Python 3.12.3 e pytest 9.2.0.
- O caso `tests/test_receiver_identities.py::test_kernel_isolation_between_sftp_importer_and_panel` foi executado como `root`.
- Resultado informado: **1 passed in 0.79s**, sem testes ignorados (skip).
- Identidades e grupos registrados:
  - `ibd-web`: UID 10001.
  - `ibd-import`: UID 10002, com grupos suplementares `ibd-web` e `ibd-sftp`.
  - `ibd-sftp`: UID 10003.
- Na verificação posterior, nenhum diretório `/tmp/ibd-identities-*` foi encontrado.
- `/opt/ibd-h25` e `/opt/ibd-h25/.venv` estavam com proprietário e grupo `root:root` e permissões `755`.
- O snapshot de base `H25-BASE-LIMPA` está disponível.

### Inferências e limites

O resultado do caso e os dados de identidade e permissões acima sustentam a aprovação do critério de isolamento entre importador SFTP e painel **no laboratório descartável**. Essa conclusão é restrita ao cenário e ao ambiente registrados; não demonstra implantação, homologação de produção, compatibilidade com a VPS nem validação com dados reais.

Este registro documenta as observações fornecidas para o encerramento. A execução como `root`, isoladamente, não comprova todos os detalhes internos do ensaio além do resultado reportado; não foram acrescentados logs ou evidências independentes a este documento.

## Ensaios locais

Em Linux, com Python e as dependências de teste instalados, execute o conjunto abaixo. O diretório temporário deve estar em um sistema de arquivos Linux local. Os testes criam seus próprios subprocessos e bancos sintéticos.

```bash
ibd_h24_tmp=$(mktemp -d /tmp/ibd-h24.XXXXXXXX)
python -B -m pytest -q -rs -p no:cacheprovider --basetemp "$ibd_h24_tmp/pytest" \
  tests/test_incident_homologation.py tests/test_incidents.py \
  tests/test_receiver_identities.py tests/test_sync.py \
  tests/test_maintenance.py tests/test_data_hardening.py
```

Os cenários de encerramento usam subprocessos que saem sem executar a limpeza do Python, em pontos controlados. O cenário de commit mantém uma conexão leitora durante a confirmação, verifica a falha SQLite e repete a operação após liberar a leitura. Os testes de journal verificam a reversão de alterações não confirmadas e preservam um journal com permissões inseguras até a revisão.

O histórico em esquema v2 exige provisionamento explícito. Confira os comandos de inicialização, adoção, backup e restauração em [Provisionar e recuperar o histórico](operacao-diaria.md#provisionar-e-recuperar-o-histórico). A habilitação do receptor em laboratório exige um par válido de banco e marcador. Os novos ensaios verificam que retirar o banco, o marcador ou ambos, ou fornecer um banco de outra identidade, interrompe a recepção e a retenção sem liberar reentregas. A execução histórica H.25 acima corresponde ao escopo registrado naquele marco. Para aceitar o esquema v2 entre três identidades, execute novamente o cenário de isolamento na VM autorizada.

## Três identidades

**Exige autorização administrativa antes da preparação e execução.** Use uma VM Linux descartável, com um ambiente Python instalado a partir do checkout sob teste. O executável, as dependências e os caminhos ancestrais do ambiente Python precisam ser legíveis e executáveis pelos três UIDs, sem acesso de escrita para eles. O teste lança cada processo com UID, GID primário e grupos suplementares da respectiva conta. Não use contas existentes de produção.

Inspecione previamente os nomes e números com `getent passwd` e `getent group`. Se houver colisão no laboratório, use outra VM descartável. Exemplo de preparação após aprovação:

```bash
sudo groupadd -g 10001 ibd-web
sudo groupadd -g 10002 ibd-import
sudo groupadd -g 10003 ibd-sftp
sudo useradd -M -u 10001 -g ibd-web -s /usr/sbin/nologin ibd-web
sudo useradd -M -u 10002 -g ibd-import -G ibd-web,ibd-sftp -s /usr/sbin/nologin ibd-import
sudo useradd -M -u 10003 -g ibd-sftp -s /usr/sbin/nologin ibd-sftp
sudo /opt/ibd-h24/.venv/bin/python -B -m pytest -q -rs -p no:cacheprovider \
  tests/test_receiver_identities.py::test_kernel_isolation_between_sftp_importer_and_panel
```

A execução deve mostrar **1 passed**. O receptor deve registrar e confirmar a rejeição como `ibd-import`, e a mesma conta deve consultar a linha. `ibd-sftp` e `ibd-web` devem receber recusa de leitura e escrita no histórico. A conta web deve consultar o SQLite do painel em `mode=ro`, com escrita negada. Registre também dono, grupo e modos dos arquivos e dos diretórios ancestrais. Um teste ignorado reprova este critério.

## Inspeção e reentrega

1. Suspenda novas entregas no laboratório e confirme que receptor e manutenção estão parados. Use `list_pending_incidents()` com a identidade do importador e o diretório de controle. Registre `event_id`, classificação, nome canônico, destino planejado e os dois estados. `quarantine_status=confirmed` registra a movimentação. `resolution_status=pending` indica que a análise do incidente continua aberta. `quarantine_status=pending` mantém uma intenção sem confirmação.
2. Preserve o histórico SQLite e eventuais auxiliares em armazenamento privado, com os processos parados. Preserve também os metadados da origem e do destino exato, sem seguir links nem abrir entradas não regulares. Registre separadamente data, autorização do operador, caminhos, identidade observada e ação tomada. Não ajuste timestamps para fazer uma evidência divergir menos.
3. Se houver uma trava órfã, confirme a ausência do processo proprietário e de qualquer recuperação em curso. Use evidência do supervisor ou do ambiente descartável, pois o marcador `.receiver.lock.recovery` não contém PID. Sob autorização e com as execuções suspensas, preserve o marcador em diretório privado antes de retomar. Na dúvida, mantenha a trava.
4. Se a única ambiguidade for uma segunda entrega sob o mesmo nome, com a quarentena original comprovada, preserve a segunda entrada fora do inbox, em área privada, sob o lock do receptor e com autorização do operador. Deixe o receptor reconciliar a intenção pelo destino original. Só reenvie pelo fluxo normal após confirmar a movimentação e registrar a decisão do operador. O receptor continua validando a reentrega como qualquer snapshot. A decisão do operador fica registrada fora do SQLite de incidentes, que ainda não possui comando de resolução.
5. Se a identidade do destino divergir, se origem e destino estiverem ausentes ou se houver dúvida sobre alteração concorrente, preserve o material e mantenha a intenção bloqueada. Há casos em que uma alteração no mesmo inode pode manter os metadados comparados. Nesses casos os metadados, por si só, não comprovam a integridade do conteúdo. Não force a confirmação no SQLite.
