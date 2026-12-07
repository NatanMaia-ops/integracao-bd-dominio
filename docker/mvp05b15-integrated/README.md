# MVP-05B.15.1 — artefatos candidatos, execução bloqueada

Preparação estática de 24/11/2026. Nenhum build, Compose, serviço ou inicialização
foi executado nesta etapa. O operador informou que os volumes receiver/panel já
existem no contexto `desktop-linux`, driver `local`, label
`ibd.lab=mvp05b15-20261124-r01`; isso precisa ser reconfirmado antes de escrever.
As autorizações de build, inicialização, SFTP e importação são independentes.

## Entradas e escopo da imagem

- Base: Python 3.12.14 Linux AMD64, digest
  `sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e`.
- Wheel: `integracao_bd_dominio-0.1.0-py3-none-any.whl`, SHA-256
  `E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED`.
- SFTP: Image ID homologado
  `sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c`;
  [Dockerfile e configuração existentes](../mvp05b14-sftp/Dockerfile).
- [Evidências do wheel e custódia](../../docs/homologacao/mvp-05b-homologacao-evidencias.md).
- [Contrato operacional e histórico v2](../../docs/operacao-diaria.md).

O Dockerfile novo instala exclusivamente o wheel aprovado, via contexto local
BuildKit `approved_wheel`; não copia `src`, checkout, `.venv` ou caches, nem usa
`uv_build`. O hash é exigido novamente dentro do build. O venv é criado
explicitamente **sem pip**; o pip da imagem-base instala nesse venv via `--python`,
com `--isolated --no-index --no-deps --require-hashes` e rede de build desabilitada.
Não há instalação global nem resolução de dependências. O artefato antigo é preservado.

**Imagem limitada ao importador/manutenção:** os caminhos `sync` e
`maintenance init-incidents` usam biblioteca padrão. As sete dependências de
distribuição declaradas pelo wheel não são instaladas nesta imagem. Portanto,
não se declara `pip check` aprovado, instalação completa da aplicação, ODBC ou
painel disponível. Importações e inicialização reais ainda exigem ensaio isolado.

O Compose do painel é uma especificação desativada por profile: imagem
`ibd-panel-lab:mvp05b15-20261124-r01-pending-approval`, autenticação vazia e
sem portas. **Não iniciar o painel.** O bundle anterior de 28 wheels não contém
`uvicorn` nem `pyodbc`. Preparar e aprovar uma imagem própria do painel, suas
dependências fixadas e a fonte DejaVu/licença é uma pendência, sem downloads nesta
etapa. Não substituir pela imagem do checkout ou pela imagem limitada do importador.
Antes de ativar, fixar a imagem aprovada, fornecer somente autenticação sintética
temporária e vincular a declaração de proveniência ao UUID/versão/data do snapshot
conforme o contrato existente; armazenamento SQLite não comprova origem real.

## Volumes, identidades e isolamento

`compose.yaml` usa JSON, subconjunto válido de YAML, para permitir conferência
estática com parsers JSON do PowerShell 5.1 sem bibliotecas adicionais.

| Recurso | Montagens e permissões previstas |
|---|---|
| Receiver externo existente | `mvp05b15-20261124-r01-receiver`: raiz `0:0 0755`; filhos `inbox` e `control` |
| Inbox | `10002:10003 3730`; SFTP monta somente `volume.subpath: inbox` em `/srv/sftp/inbox` |
| Controle | `10002:10002 0700`; importador monta receiver uma única vez em `/receiver`, preservando rename no mesmo mount/filesystem |
| Panel externo existente | `mvp05b15-20261124-r01-panel`: raiz `10002:10001 0750`; importador RW, painel RO |
| Banco, quando importado | `/panel/painel.sqlite3`: `10002:10001 0640` por política real do importador; não criar arquivo vazio manualmente |
| Chroot | `/srv/sftp` e ancestrais `0:0 0755` já pertencem à imagem SFTP homologada; não montar receiver sobre o chroot |
| Chaves futuras | Volume externo **ainda pendente**, `mvp05b15-20261124-r01-sftp-keys-pending`, subdiretórios `hostkeys` e `authorized_keys` montados RO separadamente |

A imagem define importador `10002:10002`, grupos suplementares `10001,10003`,
grupo web `10001` e entrada `passwd` SFTP `10003:10003`. Colisões abortam o build.
O grupo do inbox difere do grupo primário do importador e do grupo web. O painel
não recebe inbox/controle e o SFTP não recebe controle/SQLite. Nenhum dado persistente
usa bind mount Windows, socket Docker ou laboratório histórico.

Todos os serviços são opt-in por profiles, `network_mode: none`, sem portas,
rootfs RO, `no-new-privileges`, restart `no`, sem healthcheck e com limites de
memória/swap/CPU/PIDs/core dumps. O SFTP retém somente as capabilities homologadas
`SETUID,SETGID,SYS_CHROOT`. Os demais processos não recebem capabilities, exceto
o helper de inicialização, isolado e executado como root com
`CHOWN,FOWNER,DAC_OVERRIDE,FSETID` para preparar os diretórios privados.
`FSETID` preserva o setgid do inbox no chmod; `FOWNER` e `DAC_OVERRIDE`
permitem conferir o controle 0700 pertencente ao importador. Ele não é o importador.
O tmpfs `/work` é 
oexec`: nenhum venv é criado nele; Python e pacote já estão
na imagem. Não são herdadas montagens da imagem como dados de volume (`nocopy`).
As chaves privadas não fazem parte do contexto de build nem do repositório.

O volume de chaves NÃO é criado automaticamente (`external: true`). Seu
provisionamento requer autorização específica: host key exclusiva, diretório
`root:root 0700`, chave privada `0600`; authorized_keys root-owned, diretório
`0755`, arquivo `0644`, apenas chave pública sintética. Não reutilizar chaves do
laboratório congelado. Nenhum comando de geração/cópia de chaves é autorizado aqui.

## Próxima etapa proposta: somente revisão/config e build autorizado

Comandos abaixo são para o operador, **não executados**. Revalidar imediatamente
antes da operação. Interromper a cada saída diferente de zero; não encadear as
fases nem efetuar correções automáticas.

No PowerShell 5.1 comum, a partir da raiz do repositório:

```powershell
$ErrorActionPreference = 'Stop'
$compose = 'docker/mvp05b15-integrated/compose.yaml'
$wheel = 'C:\Users
atan\AppData\Local\Temp\ibd-wheel-08692030252b4ec99ab4b0f427bf053b\integracao_bd_dominio-0.1.0-py3-none-any.whl'
if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash -cne 'E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED') { throw 'Wheel divergente' }
docker context show
docker --context desktop-linux version
docker --context desktop-linux compose version
docker --context desktop-linux volume inspect mvp05b15-20261124-r01-receiver mvp05b15-20261124-r01-panel
docker --context desktop-linux compose -f $compose config --quiet
docker --context desktop-linux image inspect 'python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e'
```

Confirmar contexto, plataforma Linux AMD64, nomes, driver/labels dos dois volumes,
identidade/digest da base e compatibilidade efetiva do Compose. Ausência de base
local bloqueia: não baixar imagem automaticamente. Docker 29.9.2/Compose v5.6.1
são os alvos informados; parser Compose, montagem `volume.subpath`, 
`nocopy`,
limites e configuração efetiva ainda NÃO foram ensaiados nesta etapa.

**Somente após autorização separada de build**, verificar que a tag candidata
ainda não existe e preservar a identificação/hash do Dockerfile e contexto revisado:

```powershell
$wheelDirectory = Split-Path -Parent $wheel
$tag = 'ibd-importer-lab:mvp05b15-20261124-r01-layout-fsetid-candidate'
docker --context desktop-linux image inspect $tag
# Continuar apenas se o daemon respondeu e a tag está ausente.
docker --context desktop-linux build --pull=false --network=none --platform linux/amd64 --build-context "approved_wheel=$wheelDirectory" --file docker/mvp05b15-integrated/Dockerfile --tag $tag docker/mvp05b15-integrated
if ($LASTEXITCODE -ne 0) { throw 'Build falhou; preservar recursos e evidências' }
```


Após o build, conferir a configuração e presença/hash dos dois scripts no filesystem
sem iniciar o container:

```powershell
$verify = 'ibd-mvp15-image-review-' + [guid]::NewGuid().ToString('N')
$stage = Join-Path $env:TEMP $verify
New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null
docker --context desktop-linux image inspect $tag --format '{{.Id}} {{.Os}}/{{.Architecture}} {{.Config.User}} {{json .Config.Entrypoint}}'
if ($LASTEXITCODE -ne 0) { throw 'Image inspect falhou' }
docker --context desktop-linux create --name $verify --pull=never --platform linux/amd64 --network none --entrypoint /bin/true $tag
if ($LASTEXITCODE -ne 0) { throw 'Não foi possível criar container de inspeção' }
docker --context desktop-linux cp "${verify}:/opt/lab/init-layout.py" (Join-Path $stage 'init-layout.py')
docker --context desktop-linux cp "${verify}:/opt/lab/recover-inbox-setgid.py" (Join-Path $stage 'recover-inbox-setgid.py')
Get-FileHash docker/mvp05b15-integrated/init-layout.py,docker/mvp05b15-integrated/recover-inbox-setgid.py,(Join-Path $stage 'init-layout.py'),(Join-Path $stage 'recover-inbox-setgid.py') -Algorithm SHA256
```

Image inspect deve indicar Linux/AMD64, usuário padrão `10002:10002` e entrypoint
normal do importador. Compare os pares de hashes dos scripts exatamente. O container
de inspeção foi criado por este procedimento e permanece parado; não o confundir
com nem substituir o contêiner antigo de inicialização. Preservá-lo se houver falha.
Registrar Image ID resultante, base, wheel hash e configuração. Não executar
nenhum serviço como consequência do build. `--network=none` aplica-se aos RUN;
BuildKit ainda precisa resolver a base, que deve estar local. Se houver tentativa
de obtenção externa, interromper. Não usar o wheel de uma versão apenas nominalmente igual.

## Recuperação restrita da tentativa parcial 15.5

A inspeção do operador registrou `/receiver` `0:0 0755`, somente `inbox`
`10002:10003 01730` vazio, sem `control`, e `/panel` `0:0 0755` vazio.
`recover-inbox-setgid.py` aceita somente esse estado integral, confere os dois
mounts e todas as entradas antes de escrever, exige UID10002 e grupo suplementar
10003 e altera somente o modo de `inbox` para `03730`. Não cria/remover/chown
caminhos nem recupera outros modos. Se algo divergir, encerra sem alteração.
Interromper todos os contêineres que possam usar esses volumes antes da execução.

A falta de `CAP_FSETID` no helper original permite que Linux retire setgid ao aplicar chmod quando o chamador não pertence ao grupo do diretório. A correção adiciona essa capability exclusivamente ao helper de layout. Recovery roda como dono UID10002 e membro suplementar GID10003, sem capabilities. Como a imagem existente contém o inicializador antigo, construa uma tag nova e não sobrescrita `ibd-importer-lab:mvp05b15-20261124-r01-layout-fsetid-candidate`; o profile `init-layout` do Compose já aponta para ela. O inicializador corrigido recusa o volume parcial; não o executar antes da recuperação.

Com autorização específica, após reconfirmar o estado pelo operador e interromper
quaisquer contêineres consumidores, em PowerShell 5.1 na raiz do repositório:

```powershell
$compose = 'docker/mvp05b15-integrated/compose.yaml'
docker --context desktop-linux compose -f $compose --profile recover-inbox create --no-build --pull never recover-inbox
docker --context desktop-linux compose -f $compose ps --all
# Inspecionar o NOVO contêiner recover-inbox: tag layout-fsetid-candidate,
# UID/GID efetivo 10002:10002, grupo suplementar 10003, exatamente dois mounts
# (receiver RW, panel RO), rede none, portas vazias, rootfs RO, CapDrop ALL,
# sem CapAdd, no-new-privileges e restart=no. Não iniciar se houver divergência.
docker --context desktop-linux compose -f $compose --profile recover-inbox start --attach recover-inbox
```

Exigir somente `PASS_RECOVERED_KNOWN_INBOX_SETGID_ONLY` e exit code 0. Depois,
inspecionar modo `03730`, UID/GID `10002:10003`, inbox vazia, controle ausente e
panel ainda vazio. A recuperação não cria controle nem SQLite. Se falhar, preservar
o estado e reconciliar manualmente; não repetir nem remover recursos. O contêiner
anterior `init-layout` permanece preservado e não é referenciado pelo serviço novo.
## Finalização única do layout recuperado — MVP-05B.15.8

O estado informado pelo operador após o recovery é receiver raiz `0:0 0755`,
inbox única vazia `10002:10003 03730`, sem control; panel vazio `0:0 0755`.
`finalize-layout.py` confere ambos como mounts e valida todos esses dados antes da
primeira escrita. Cria somente control `10002:10002 0700`, altera somente a raiz
panel para `10002:10001 0750`, e verifica conteúdo vazio, identidade da inbox e
`st_dev` compartilhado inbox/control. Não cria SQLite, histórico nem marcador.
Falha após a primeira operação deixa o estado para reconciliação, sem rollback.

O serviço Compose exclusivo `finalize-layout` usa a nova tag
`ibd-importer-lab:mvp05b15-20261124-r01-finalize-layout-candidate`, UID root,
CapDrop ALL e CapAdd somente `CHOWN,FOWNER,DAC_OVERRIDE`: CHOWN atribui UID/GID;
FOWNER permite chmod após a troca de proprietário; DAC_OVERRIDE permite confirmar
que o diretório control 0700 continua vazio. Não usa FSETID, não publica portas,
usa rede none/rootfs RO e monta apenas os dois volumes externos.

Verificações e comandos propostos, ainda não executados. PowerShell 5.1, raiz do repo:

```powershell
$ErrorActionPreference = 'Stop'
$compose = 'docker/mvp05b15-integrated/compose.yaml'
$wheel = 'C:\Users\natan\AppData\Local\Temp\ibd-wheel-08692030252b4ec99ab4b0f427bf053b\integracao_bd_dominio-0.1.0-py3-none-any.whl'
$tag = 'ibd-importer-lab:mvp05b15-20261124-r01-finalize-layout-candidate'
if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash -cne 'E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED') { throw 'Wheel divergente' }
docker --context desktop-linux version
docker --context desktop-linux volume inspect mvp05b15-20261124-r01-receiver mvp05b15-20261124-r01-panel
docker --context desktop-linux compose -f $compose config --quiet
docker --context desktop-linux image inspect $tag
# Só construir se o daemon respondeu e confirmou que a tag não existe.
$wheelDirectory = Split-Path -Parent $wheel
docker --context desktop-linux build --pull=false --network=none --platform linux/amd64 --build-context "approved_wheel=$wheelDirectory" --file docker/mvp05b15-integrated/Dockerfile --tag $tag docker/mvp05b15-integrated
if ($LASTEXITCODE -ne 0) { throw 'Build falhou; preservar imagens e evidências' }
```

A seguir, inspecionar Image ID, plataforma e configuração e criar um contêiner
parado de inspeção para comparar SHA-256 do `/opt/lab/finalize-layout.py` na
imagem com o arquivo fonte. Não o iniciar. Preservar o contêiner antigo de
`init-layout`; esta tag e serviço são novos.

Somente após conferir que o script está presente e os dois volumes mantêm
exatamente o estado acima, e obter autorização própria para finalizar:

```powershell
$prior = @(docker --context desktop-linux compose -f $compose ps -aq finalize-layout)
if ($prior.Count -ne 0) { throw 'Já existe contêiner finalize-layout; preservar e reconciliar' }
docker --context desktop-linux compose -f $compose --profile finalize-layout create --no-build --pull never finalize-layout
$id = @(docker --context desktop-linux compose -f $compose ps -aq finalize-layout)
if ($id.Count -ne 1) { throw 'Contêiner novo não identificado univocamente' }
docker --context desktop-linux inspect $id[0] --format '{{.Config.Image}} {{.Config.User}} {{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapAdd}} {{json .HostConfig.CapDrop}} {{json .HostConfig.PortBindings}} {{json .Mounts}}'
# Iniciar apenas depois de verificar tag, root, rede none, rootfs RO, capabilities
# exatas, nenhum port binding e mounts receiver/panel exatos.
docker --context desktop-linux compose -f $compose --profile finalize-layout start --attach finalize-layout
```

PASS requer marcador `PASS_LAYOUT_FINALIZED_HISTORY_AND_SQLITE_ABSENT`, ExitCode 0,
inbox ainda vazia e inalterada `10002:10003 03730`, control vazio `10002:10002 0700`,
panel vazio `10002:10001 0750`, e `st_dev(inbox)==st_dev(control)`. Se qualquer
pré-condição divergir, não iniciar. Se execução falhar ou o marcador faltar,
preservar volumes e container; não repetir, remover nem reverter automaticamente.
## Inicialização futura, autorização independente

1. Revisar inspeções dos volumes e da imagem construída. Confirmar ambos vazios,
   raízes `0:0 0755`, filesystem Linux, ausência de links e de outro processo que
   use os volumes. Labels não são mecanismo de autorização; manter exclusividade.
2. Criar somente o contêiner helper, inspecionar isolamento e nomes exatos dos
   mounts e então iniciá-lo, mediante autorização. `init-layout.py` valida os dois
   volumes antes da primeira alteração, recusa qualquer conteúdo preexistente e
   gera apenas diretórios/permissões previstos. Não copia/runtime nem cria banco.
3. Após PASS do layout, verificar por inspeção POSIX independente ownership,
   modos e ancestrais. Inbox/controle devem estar no mesmo mount do importador;
   comprovar rename atômico com artefato sintético em etapa especificamente autorizada.
4. Criar/inspecionar/iniciar o helper `init-history` como UID10002, grupos10001/10003,
   usando o comando real `maintenance init-incidents`. Ele cria banco v2 e marcador
   com UUID correspondente; não editar nem fabricar nenhum dos dois.
5. Conferir integridade e identidade do par usando as rotinas existentes, antes
   de importar. Não criar `painel.sqlite3` nesta preparação: a primeira importação
   validada cria o esquema real e aplica `IBD_SQLITE_READ_GID=10001`/modo0640.

Comandos futuros, cada criação/início sujeito à revisão e autorização da fase:

```powershell
docker --context desktop-linux compose -f $compose --profile init-layout create --no-build --pull never init-layout
docker --context desktop-linux compose -f $compose ps --all
# INSPECIONAR o contêiner criado: imagem, mounts exatos, rede none, sem portas,
# rootfs RO, capabilities somente CHOWN/FOWNER/DAC_OVERRIDE e nenhum mount inesperado.
docker --context desktop-linux compose -f $compose --profile init-layout start --attach init-layout
# PARAR: conferir ExitCode=0 e PASS_LAYOUT_ONLY_HISTORY_AND_SQLITE_NOT_INITIALIZED.

# SOMENTE APÓS revisão do layout e nova autorização:
docker --context desktop-linux compose -f $compose --profile init-history create --no-build --pull never init-history
# INSPECIONAR UID/GID, grupos, receiver único RW, rede none, rootfs RO e cap_drop ALL.
docker --context desktop-linux compose -f $compose --profile init-history start --attach init-history
# PARAR: conferir ExitCode, banco v2, marcador, UUID e permissões reais.
```

Não fornecer `up` geral, `down -v`, `prune` ou retries. Os profiles SFTP/importador/painel
permanecem bloqueados. Sem portas/rede neste Compose, ele também não autoriza o
sender Windows: uma futura publicação exclusiva `127.0.0.1:2222` exige revisão própria.

## Critérios de aceite e parada

- PASS estático: wheel íntegro; contas/grupos declarados; volumes externos exatos;
  SFTP limitado ao inbox; painel RO; sem portas, rede, segredos ou checkout como pacote.
- PASS de build futuro: imagem candidata registrada com wheel aprovado, comandos
  offline e validação dos imports efetivos do caminho do importador em ensaio próprio.
- PASS de inicialização: layout conferido e histórico v2 válido, sem arquivos extras;
  não equivale a PASS de transferência/importação ou painel.
- Qualquer conteúdo inesperado, link, estado parcial, modo divergente, mount extra,
  ausência de subpath, falha de histórico ou falta de evidência: interromper e preservar.
  Não reaplicar o helper sobre volume parcialmente inicializado nem corrigir ACLs/modos
  automaticamente. Não remover volumes, contêineres, chaves ou evidências como rollback.
- O arquivo recebido deverá ser testado no envio Windows real: `10003:10003 0640`,
  nlink1 e SHA-256 igual. Umask0027 não acrescenta permissão ausente na origem.
- Exclusividade entre importador/manutenção e reconciliação de locks/UUID após falha
  são obrigatórias. Erro após commit SQLite não autoriza reenvio/importação cega.
- Wheel/13 testes SFTP e 271 testes offline não homologam este Compose, persistência,
  Windows→Docker, produção, Domínio real ou decisões funcionais ainda pendentes.

**Parecer:** GO para revisão dos artefatos e solicitação de build controlado;
NO-GO para executar serviços, alterar volumes ou declarar laboratório integrado pronto.
