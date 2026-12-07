# MVP-05B — Runbook do build e da homologação offline

Registro documental de 24/11/2026. Marco congelado: MVP-05B.13G.9.
Este documento não autoriza executar os comandos abaixo, instalar uma release ou
acessar ambientes operacionais. Os resultados estão no
[registro de evidências](mvp-05b-homologacao-evidencias.md).

## Objetivo e arquitetura

Produzir um wheel não editável e conferir o pacote instalado sem depender do
checkout durante sua execução:

```text
manifesto aprovado para a rodada -> snapshot conferido -> build Docker sem rede
-> wheel candidato -> inspeção ZIP/RECORD/fontes -> instalação em venv descartável
-> testes sintéticos de regras -> testes ASGI, SQLite sintético e PDFs
```

O wheel identifica bytes da árvore candidata, não apenas uma versão ou um HEAD.
Não usar a `.venv` editável do desenvolvedor como distribuição protegida.
Construção, homologação sintética e implantação exigem decisões independentes.

## Ambiente e artefatos de referência

| Item | Referência congelada |
| --- | --- |
| Host do procedimento | Windows; PowerShell 5.1 |
| Execução isolada | Docker Desktop com Engine Linux; plataforma `linux/amd64` |
| Python | CPython 3.12.14 |
| Imagem | `python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e` |
| Backend | `uv_build==0.12.10`; wheel Linux AMD64, sem dependências adicionais declaradas |
| Pacote | `integracao_bd_dominio-0.1.0-py3-none-any.whl` |
| Fonte Unicode | DejaVu Sans 2.37, TTF e licença preservados |
| Testes integrados | pytest 9.2.0; conjunto fechado de 28 dependências |

Os hashes integrais e a relação de dependências constam nas
[evidências](mvp-05b-homologacao-evidencias.md). Não substituir versões, hashes,
imagem ou fonte para superar uma falha. O backend deve satisfazer a faixa de
[pyproject.toml](../../pyproject.toml); o lock de runtime não é um lock do backend.

## Alternativas históricas e escolha efetivamente utilizada

Foram preparados runtime Windows, handoff protegido e configuração Windows
Sandbox. Segundo o operador, o Sandbox ficou indisponível; não foi a plataforma
do build e da homologação finais. Docker Linux foi utilizado com a imagem local
fixada, pip e backend Linux. O wheel Windows de `uv_build` não serve ao Linux.

Os scripts [prepare Windows](../../scripts/mvp05b13g2-prepare.ps1),
[build Windows](../../scripts/mvp05b13g2-build.ps1),
[validação Windows](../../scripts/mvp05b13g2-validate.ps1) e
[configuração Sandbox](../../scripts/mvp05b13g4-sandbox.wsb) são referências
históricas; não são o procedimento Linux final nem devem ser executados
automaticamente. Os scripts finais de homologação ainda contêm caminhos locais
fixos: revê-los e parametrizá-los exige uma alteração separada antes de reutilizar
em outra máquina. Não renomear diretórios para contornar suas guardas.

## Entradas reproduzíveis, independentes dos caminhos temporários

Definir, em uma nova rodada autorizada, caminhos absolutos locais para:

- `$Checkout`: árvore candidata revisada, sem acesso a dados ou credenciais.
- `$SourceManifest`: cópia conferida do
  [manifesto de 43 arquivos](mvp-05b13g1-source-manifest.json).
- `$SourceSnapshot`: diretório exclusivo contendo os 43 arquivos, preservando
  caminhos relativos. Inclui fontes em `src/integracao_bd_dominio`, entradas de
  build e auxiliares do launcher/sender; estes auxiliares não são executados.
- `$BackendDirectory`: apenas o wheel Linux aprovado de `uv_build`.
- `$OutputDirectory`: diretório novo, vazio e gravável pelo usuário do contêiner.
- `$DependencyDirectory`, `$DependencyInventory` e `$FontDirectory`: bundle fechado
  de teste, inventário e fonte com avisos de licença.

Antes da primeira cópia, validar o hash do manifesto, seus 43 registros, caminhos
relativos seguros, unicidade, ausência de links e a presença de arquivos novos
necessários. Conferir tamanho/SHA-256 de cada fonte antes e depois da cópia.
O snapshot não contém `.git`, `.venv`, caches, segredos ou arquivos fora da lista.
Registrar HEAD, branch e diffs relevantes sem descartá-los. O manifesto original
declara `NOT_APPROVED`: produzir inventário não equivale a aprovar uma release.
Os 38 arquivos do pacote são um subconjunto dos 43 insumos de build.

Para qualquer reprodução, reconfirmar todos os hashes publicados neste marco.
Um hash recém-calculado sem uma referência aprovada não comprova procedência.
Preservar o wheel antigo e escolher saída exclusiva; nunca sobrescrever `dist`.

## Receita Linux para uma reprodução autorizada

O bloco abaixo reconstrói o procedimento a partir dos comandos preparados na
13G.5 e do build Linux confirmado pelo operador. A invocação literal e o log
integral daquele build não foram encontrados junto ao wheel nesta leitura.
Logo, este bloco é uma receita de reprodução, não uma transcrição de execução.
Não foi executado durante o encerramento documental.

Requisitos prévios: snapshot validado, backend e imagem locais, nome de contêiner
livre, saída vazia e permissão de escrita nessa saída. As quatro variáveis de
caminho são entradas do operador; nenhuma aponta obrigatoriamente para `%TEMP%`.

```powershell
$Image = 'python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e'
$BackendSha256 = 'AAF1AF03B94E56DD40A343280CF80AAB4B7FA3135FD7EDC3553F75746D6CA86C'
$BackendName = 'uv_build-0.12.10-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'
if ((Get-FileHash -LiteralPath (Join-Path $BackendDirectory $BackendName) -Algorithm SHA256).Hash -cne $BackendSha256) {
    throw 'NO-GO: backend divergente'
}
docker image inspect $Image --format '{{.Id}} {{.Os}}/{{.Architecture}}'
# Exigir imagem local correta e linux/amd64 antes do comando de construção.
$ContainerName = 'ibd-offline-build-' + [guid]::NewGuid().ToString('N')
docker run --pull=never --platform linux/amd64 --name $ContainerName `
  --network none --read-only --user 1000:1000 `
  --cap-drop ALL --security-opt no-new-privileges:true `
  --ipc none --restart no --no-healthcheck `
  --memory 512m --memory-swap 512m --cpus 1 --pids-limit 64 `
  --tmpfs /work:rw,exec,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700 `
  --mount "type=bind,source=$BackendDirectory,target=/backend,readonly" `
  --mount "type=bind,source=$SourceSnapshot,target=/source,readonly" `
  --mount "type=bind,source=$OutputDirectory,target=/output" `
  --env HOME=/work --env TMPDIR=/work --env PYTHONDONTWRITEBYTECODE=1 `
  --env PIP_CONFIG_FILE=/dev/null --entrypoint /bin/sh $Image -ec '
    python -I -B -m venv /work/venv
    printf "%s\n" "uv-build==0.12.10 --hash=sha256:aaf1af03b94e56dd40a343280cf80aab4b7fa3135fd7edc3553f75746d6ca86c" > /work/backend.txt
    /work/venv/bin/python -I -B -m pip --isolated install --no-index --no-deps --require-hashes --find-links=/backend -r /work/backend.txt
    cp -R /source /work/source
    /work/venv/bin/python -I -B -m pip --isolated wheel --no-index --no-deps --no-cache-dir --no-build-isolation --wheel-dir=/output /work/source
  '
if ($LASTEXITCODE -ne 0) { throw 'NO-GO: preservar contêiner, saída e logs; não repetir automaticamente' }
```

O build é a exceção que precisa de uma saída host gravável exclusiva. Na
homologação integrada final, os sete mounts são RO; os testes escrevem apenas no
tmpfs. Nenhum dos casos monta o checkout inteiro ou o socket Docker.
`--no-index` evita resolução por índice, mas a barreira de rede é `--network none`.
`--pull=never` impede download implícito de imagem. Não se instala backend no host.

## Validação do wheel e homologação

1. Exigir um único wheel esperado; calcular SHA-256 e registrar tamanho, fontes
   utilizadas e versões. Uma nova construção não herda automaticamente a
   aprovação criptográfica do wheel deste marco.
2. Usar o [validador ZIP](../../scripts/mvp05b13g4-validate-wheel.py) contra o
   snapshot e o manifesto. Ele usa somente a biblioteca padrão e não importa o
   pacote. Não executar Python com `-O`/`-OO`: o validador utiliza `assert`.

   ```powershell
   # Com interpretador previamente autorizado; não instala o wheel.
   python -I -B scripts/mvp05b13g4-validate-wheel.py $OutputDirectory $SourceSnapshot $SourceManifest
   ```

3. Conferir METADATA, WHEEL, RECORD e os 38 arquivos esperados, incluindo hashes
   e tamanhos. Aceitar apenas diretórios ancestrais legítimos e vazios. Diretórios
   podem estar ausentes do RECORD; arquivos não podem. Rejeitar duplicidades,
   links, caminhos inseguros e entradas inesperadas. O
   [revisor PowerShell](../../scripts/mvp05b13g4-review-output.ps1) contém a
   conferência independente; seu fluxo principal depende do layout histórico.
4. Após autorização separada, utilizar a
   [homologação limitada](../../scripts/mvp05b13g7-functional.ps1) e a
   [homologação integrada](../../scripts/mvp05b13g8-integrated.ps1) em seus layouts
   revisados. O usuário do contêiner é `1000:1000`; não é uma conta Windows.
5. Conferir `inspect-created.json` antes de iniciar: imagem, sete mounts RO,
   destinos/origens, rede `none`, portas ausentes, root filesystem RO, capacidades
   removidas e `no-new-privileges:true`. O tmpfs `/work` deve ser `rw,exec,nosuid,nodev`.
6. Instalar os 28 wheels com `--no-index --no-deps --require-hashes` e o projeto
   por wheel aprovado, também com hashes. Não instalar Uvicorn/pyodbc para este
   recorte ASGI; o teste não homologa todas as dependências operacionais do projeto.
7. Montar a fonte em `/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf`, preservando
   sua licença. Validar o hash antes de usar; não trocar a aplicação nem a fonte
   para contornar falha de PDF.
8. Exigir resultado estruturado, 271 coletados/aprovados, zero falhas/erros/skips,
   pytest ExitCode 0 e contêiner `exited`, ExitCode 0, sem OOM/restart.

## Codificação, diagnóstico e interrupção

| Problema histórico | Solução e limite da evidência |
| --- | --- |
| Runtime Windows: caminhos longos em `System.IO.File.Copy` | Robocopy e operações de leitura/hash com caminho estendido; não completar runtime a partir do perfil do administrador. Docker final usa runtime da imagem. |
| `PermissionError` antes de instalar | Solicitar `exec` no tmpfs e conferir `/proc/self/mountinfo`. O erro inicial não registrou a syscall; a atribuição exclusiva a `noexec` permaneceu hipótese. A configuração corrigida executou o fluxo final. |
| Docker CLI fora do PATH do Codex | Executar somente no PowerShell do operador onde CLI e daemon foram comprovados; não instalar ou elevar para contornar o sandbox. |
| Diretórios legítimos no ZIP | Separar arquivos/diretórios, preservar validação RECORD e rejeitar extras. |
| `Config.Volumes` omitido | Consultar explicitamente `{{json .Config.Volumes}}`, exigindo `null` ou objeto vazio. |
| Array JSON aninhado no PowerShell 5.1 | Atribuir `ConvertFrom-Json` diretamente antes de extrair o único elemento; não envolver a resposta prematuramente em outro array. |
| Unicode do teste corrompido | `.ps1` UTF-8 com BOM; Python gerado em UTF-8 explícito; escapes Unicode nas expectativas. Regra ASO e wheel não foram alterados. |
| Pin SHA-256 de testes em caixa diferente | Validar 64 dígitos hexadecimais e normalizar caixa; comparar os bytes originais, sem reserialização permissiva. |
| URI SQLite sintético recusado | Aceitar o URI `file:///work/pytest/...?...` apenas com `mode=ro`, sem autoridade remota, traversal ou escape do diretório resolvido. |
| Marcador JSON concatenado ao progresso pytest | Nova linha explícita antes de `IBD_G8_TESTS=` e `IBD_G8_RESULT=`. Exigir um marcador único e contagens coerentes. |
| `docker cp` de arquivo em tmpfs após parar | tmpfs não é persistência. Recuperar resultado por stdout/logs e gravar evidências no host, sem depender de cópia do tmpfs. |
| stderr nativo tratado como erro PowerShell | Separar diagnóstico da avaliação do código de saída; preservar stdout/stderr e erro primário. |

Os testes permitem o socketpair local AF_UNIX necessário ao asyncio, bloqueiam
sockets INET/DNS e subprocessos na fase de teste, e restringem SQLite à área
sintética. Não desabilitar essas guardas para obter PASS.

Em qualquer falha, interromper: preservar logs, inspeções, contêiner e artefatos
parciais. Não apagar, reparar ACLs, repetir automaticamente, reutilizar o mesmo
RunId ou substituir o erro primário por uma falha de coleta. Falta de relatório,
marcador duplicado, skip, OOM ou contagem inesperada não é PASS. Ausência de erros
na instalação não é aprovação dos testes. O aviso de depreciação HTTPX/Starlette
observado deve ser acompanhado em trabalho separado, sem alterar este bundle.

## Custódia definitiva das evidências — MVP-05B.13G.11

Atualização documental de 24/11/2026, baseada nas verificações finais informadas
pelo operador. A localização definitiva é
`C:\ProgramData\IBD\homologacao\mvp-05b\custody-20261124-final`.
Os caminhos temporários das execuções anteriores permanecem referências históricas;
as origens foram preservadas, conforme confirmação do operador.

- Manifesto: `custody-manifest.json`.
- SHA-256: `0C420A9CC0277DF5C5DCAA424D848AB99E964EDC4C6FDFA2709095E0FB757D2E`.
- Pin: `custody-manifest.sha256`.
- Resultados informados: `ManifestoIntegro: True`, `PinConfere: True` e
  `TotalArquivos: 56`: 53 arquivos de evidências e três arquivos de controle.
- Permissões da raiz informadas: SYSTEM e Administradores com controle total;
  `NATANZINHO\natan` com leitura e execução; sem permissões herdadas na raiz.

A verificação final informada cobre manifesto, pin e contagem. Esta atualização
não acessou a custódia nem realizou nova verificação independente dos hashes
individuais. As cópias documentais já custodiadas permanecem como registros do
marco anterior; esta revisão dos documentos no repositório não as substitui.
O detalhamento está no [registro de evidências](mvp-05b-homologacao-evidencias.md).
Não há autorização de limpeza das origens ou de alteração da custódia.

## Limites do marco

PASS offline cobre os bytes e os cenários sintéticos registrados. Não aprova
SQL Anywhere/ODBC nativo, banco Domínio, credenciais, transporte SFTP, agendamento,
implantação Windows protegida, VPS ou produção. A homologação real das regras de
negócio continua dependente das decisões funcionais e dos relatórios oficiais.
Consultar o [estado do projeto](../projeto/ESTADO-ATUAL.md) sem interpretar suas
anotações históricas como substitutas deste registro congelado.
