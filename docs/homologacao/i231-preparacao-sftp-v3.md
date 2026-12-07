# I23.1 — Preparação de ensaio SFTP v3

Estado: preparação estática; **NO-GO para execução** enquanto os bloqueios abaixo não forem resolvidos. Este roteiro não é evidência de autenticação ou transferência. Não reutilizar o laboratório Host-Only congelado, os volumes históricos nem credenciais de produção.

## Recursos existentes

- `docker/mvp05b14-sftp/sshd_config`: porta 2222, IPv4 `0.0.0.0` **dentro do contêiner**, autenticação por chave, usuário `ibd-sftp-lab`, chroot `/srv/sftp`, `internal-sftp` em `/inbox`, forwarding desabilitado. A escuta interna não prova isolamento na máquina hospedeira.
- `docker/mvp05b15-integrated/compose.yaml`: perfis e volumes históricos externos, `network_mode: none`, sem portas publicadas; não pode receber conexão Windows como está. O importador usa imagem de wheel antigo fixado, não demonstrado como contendo I23. Não executar o Compose histórico contra seus volumes.
- `scripts/mvp05b15-init-sftp-keys.sh`: inicializador com checagens estritas e caminhos `/keys` e `/input/ibd-sftp-lab.pub`; requer imagem, montagem, identidade e volumes novos previamente revisados.
- `scripts/homologacao/sftp-windows/`: verificadores e supervisor históricos. `docker-adapter.ps1` fixa IDs de contêiner e rede antigos e não é um inicializador genérico de rodada nova. O runbook registra bloqueios e evidências indisponíveis; não tratar resultados históricos como atuais.
- `tests/test_i23_transport_v3.py` e `tests/test_i22_end_to_end.py`: fixtures sintéticos e verificação offline. O SFTP desses testes é simulado.

## Pré-requisitos e bloqueios

1. Autorizar uma única rodada nova, com ID único; aprovar executor, direitos efetivos e diretórios novos protegidos fora do repositório, sem reparse points e sem reutilizar recursos históricos.
2. Comprovar disponibilidade e procedência do Docker local, imagem SFTP fixada, OpenSSH e runtime de receptor I23. A imagem de importador histórica é anterior ao v3: não presumir que a contém. É necessário obter e aprovar artefato do código I23 e dependências offline; a disponibilidade ainda não foi comprovada.
3. Preparar e revisar uma configuração **nova**, com volumes novos para chaves, inbox/controle e SQLite, permissões/UID/GID efetivos e capacidade de renomeação atômica dentro do mesmo filesystem. O SFTP deve acessar somente inbox; o receptor deve manter controle e banco isolados do SFTP. A aplicação pode consultar o SQLite em processo, sem abrir porta.
4. Definir e verificar uma topologia cujo único ponto de entrada seja `127.0.0.1:2222` no host. Confirmar ausência de listener conflitante e comprovar, inclusive na configuração efetiva do Docker/WSL, que não há publicação em `0.0.0.0`, IPv6 ou interface externa. O Compose histórico com rede `none` não satisfaz esse requisito e não deve ser iniciado como solução.
5. Gerar chaves exclusivas novas; capturar fingerprint da host key por canal independente, a partir do arquivo público gerado no volume protegido, e aprovar o valor antes da conexão. Construir `known_hosts` com essa chave aprovada para `[127.0.0.1]:2222`, sem confiar em `ssh-keyscan` da conexão a testar. Criar outra entrada de identidade deliberadamente incorreta para o caso negativo, sem modificar a chave aprovada.
6. Preparar snapshot v3 exclusivamente sintético por I21, com duas empresas, `monitoramento_saude` e data-base explícita; gravá-lo na origem privada. Habilitar `IBD_ALLOW_SNAPSHOT_V3=yes` apenas no processo receptor do ensaio. Registrar UUID e SHA-256 do JSON antes do envio, sem registrar segredos ou conteúdo pessoal.

## Comandos seguros de inspeção local

Estes comandos são somente leitura e não iniciam daemon ou rede; a primeira linha deve ser executada na raiz do projeto. A saída de `Get-Command` comprova somente presença do executável, não sua procedência ou acesso ao daemon.

```powershell
Get-Command docker.exe, sftp.exe, ssh-keygen.exe -ErrorAction SilentlyContinue | Select-Object Name, Source
Get-Content docker/mvp05b14-sftp/sshd_config
Get-Content docker/mvp05b15-integrated/README.md
Get-Content docs/homologacao/mvp-05b16-sftp-windows-runbook.md
```

Teste offline direcionado, com a raiz temporária externa autorizada na I21/I22; o caminho final deve ser novo, sem sobrescrever diretório anterior:

```powershell
.venv/Scripts/python.exe -m pytest tests/test_i23_transport_v3.py tests/test_attempt_delivery.py -q -p no:cacheprovider --basetemp=C:/Users/natan/AppData/Local/JetBrains/PyCharm2026.3/ai-agent-extensions/agents/air-views/e273d45e827472f14861cfee0aea46cf/codex/0bc72524828d5475/i231-offline
```

## Sequência da futura rodada autorizada

Após todos os pré-requisitos passarem, criar e inspecionar somente recursos com o ID exclusivo; inicializar as chaves e o layout novos; iniciar o servidor isolado; conferir listeners e identidade efetiva; executar primeiro o caso de host key incorreta e confirmar rejeição sem arquivo `ready`; executar uma transmissão v3 pelo `SFTPTransport` da I23 usando a chave e `known_hosts` aprovados; comparar SHA-256 da origem, cópia custodiada e importação; verificar manifesto, `ready`, UUID, fonte e empresas; executar o receptor I23 sobre a inbox com v3 habilitado e consultar o SQLite. Repetir com interrupção controlada antes de `ready`, verificando que o último snapshot válido permanece. Não executar retentativas automáticas após resultado remoto incerto.

Interromper na primeira divergência ou incerteza, preservar o estado e registrar a etapa sem imprimir chaves, credenciais ou dados. Ao encerrar, parar somente os processos/contêineres comprovadamente criados pela rodada; verificar que deixaram de escutar. Preservar volumes e evidências para revisão; exclusão exige identificação inequívoca e autorização abrangendo os recursos exatos. Não usar `down -v`, `prune` ou remoção por padrão de nome.

**Comandos operacionais finais ainda não estão disponíveis:** a topologia nova, o artefato do receptor I23 e a identidade de execução não foram determinados e verificados. Os scripts históricos têm IDs, volumes e/ou imagens fixos; apresentá-los como comandos de execução da nova rodada seria inseguro e não reproduziria o fluxo v3. Após revisão desses bloqueios, os comandos devem fixar explicitamente os IDs e caminhos novos antes da autorização de execução.
