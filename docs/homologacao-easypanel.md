# Painel demo no Easypanel

**Antes de dados reais:** o peer confiável deve normalizar os cabeçalhos com
base em uma origem autenticada do esquema. Confiar no IP de um Traefik que usa
`forwardedHeaders.insecure=true`, ou em um endpoint compartilhado do Swarm, não
basta. Ver o [parecer sobre proxy HTTPS](seguranca-proxy-https.md), com alternativas,
limites, testes e reversão. O 200 da homologação não libera dados reais.

## Escopo e configuração da imagem

O `Dockerfile` da raiz executa somente
`integracao_bd_dominio.web:get_app --factory`, por Uvicorn em `0.0.0.0:8000`,
com um worker e UID/GID 10001. Não inicia extração, sender, sincronização,
SFTP ou agendadores. Não precisa de volume para dados fictícios.

O ambiente padrão é `IBD_WEB_ENV=production` e `IBD_WEB_DATA_MODE=demo`.
`production` seleciona a política de segurança HTTP, não a fonte dos dados.
`DemoSource` usa dados fictícios definidos no código e não abre conexão ODBC.
`development` seria incompatível com o acesso externo: o middleware exige que
tanto o cliente quanto o Host sejam loopback/localhost. Publicar a porta de
um container em localhost não torna automaticamente o cliente interno loopback.

Em `production`, toda requisição, inclusive `/health`, exige esquema ASGI HTTPS.
O proxy termina TLS e envia HTTP internamente com `X-Forwarded-Proto: https`.
O Uvicorn só aceita esse cabeçalho de origens configuradas como confiáveis.
O padrão da imagem, `FORWARDED_ALLOW_IPS` vazio, não confia em nenhuma origem;
sem a configuração do proxy, o acesso é rejeitado com 403. Não alterar o
middleware para contornar essa regra.

Python 3.12.14 e uv 0.12.16 estão fixados por digest de manifesto multiarch.
Os registros públicos consultados oferecem ambos para Linux amd64 e arm64.
`uv sync --locked --no-dev --no-editable` usa as versões e hashes de `uv.lock`
e falha se o lock estiver desatualizado. O runtime recebe somente a `.venv`
instalada, sem uv, ferramentas de desenvolvimento ou árvore de build. Essa
estratégia segue a [documentação do uv para Docker](https://docs.astral.sh/uv/guides/integration/docker/).

Os pacotes nativos vêm de índices Debian assinados do snapshot
`20261101T000000Z`: DejaVu para exportação PDF, libodbc2 e libstdc++6 para a
dependência pyodbc já existente. libodbc2 é somente o gerenciador UnixODBC;
nenhum driver, servidor ou banco SQL Anywhere é instalado. A desativação de
`Check-Valid-Until` permite o índice histórico; a verificação de assinatura
APT continua ativa. Revise digests, snapshot e lock periodicamente para aplicar
atualizações de segurança. Isso fixa os insumos; não promete imagem idêntica
byte a byte entre ferramentas/builders diferentes.

`.dockerignore` usa lista de permissão: metadados do projeto, módulos Python,
HTML, CSS e SVG nas pastas específicas. `.venv`, `.git`, caches, testes, docs,
dist, arquivos locais, `.env`, bancos, snapshots e chaves ficam fora do contexto.
Novos tipos de asset ou novas subpastas precisam ser liberados explicitamente.
O Dockerfile também evita `COPY . .`, ARGs de autenticação e segredos no build.

## Configurar o serviço existente, em uma etapa futura

Nenhuma configuração foi aplicada à VPS durante esta preparação. No serviço
`sped-c170-fixer / ibd-painel`, manter a origem já escolhida:

| Campo | Configuração |
| --- | --- |
| Repositório | `NatanMaia-ops/integracao-bd-dominio` |
| Branch | `main` |
| Contexto de build | Raiz do repositório (`.` ou `/`, conforme o campo da interface) |
| Dockerfile | `Dockerfile`, na raiz |
| Comando de início | Manter o CMD da imagem; sem override para extrator ou scripts |
| Réplicas | 1 nesta homologação |
| Domínio | Hostname exclusivo de homologação, na raiz `/` |
| HTTPS público | Habilitado com certificado válido e redirecionamento HTTP → HTTPS |
| Destino do domínio | Protocolo interno HTTP, porta do container `8000` |
| Publicação de porta no host/Swarm | Nenhuma para `8000`; acesso apenas pelo proxy |
| Volumes | Nenhum banco, snapshot ou diretório de operação |

O [Easypanel documenta builds por Dockerfile, variáveis e destino de domínio](https://easypanel.io/docs/services/app).
O tráfego HTTP deve passar por Domains/proxy; publicar uma porta de serviço
Swarm pode expô-la pelo routing mesh, conforme a
[documentação Docker](https://docs.docker.com/engine/swarm/services/#publish-ports).
`EXPOSE 8000` na imagem não publica a porta por si só.

Fornecer estas variáveis no ambiente do serviço, sem fixar valores secretos
no Dockerfile, repositório, build args ou comandos:

| Variável | Valor esperado |
| --- | --- |
| `IBD_WEB_ENV` | `production` |
| `IBD_WEB_DATA_MODE` | `demo` |
| `IBD_WEB_USER` | Usuário exclusivo de homologação |
| `IBD_WEB_PASSWORD` | Senha forte e exclusiva de homologação |
| `IBD_WEB_SESSION_SECRET` | Segredo estável gerado por fonte criptográfica, recomendado 48 bytes aleatórios codificados em URL-safe base64 |
| `IBD_WEB_SESSION_MAX_AGE_SECONDS` | Opcional; padrão `28800`, permitido de `60` a `86400` |
| `FORWARDED_ALLOW_IPS` | IP(s) verificados do proxy que chega ao container, separados por vírgula; ou CIDR de uma rede dedicada e restrita ao proxy/aplicação |

O segredo em `production` precisa de pelo menos 43 caracteres, 16 caracteres
distintos e ser diferente do usuário/senha. Não compartilhar as credenciais
de operação com esta demonstração. Sem autenticação configurada, a aplicação
falha na inicialização. Manter o segredo estável entre reinícios; trocá-lo
invalida as sessões existentes.

O IP observado no container pode ser o de uma tarefa Traefik ou outro salto
da rede overlay; não presumir `127.0.0.1`. Confirmar a topologia e a origem
efetiva ao configurar a homologação. Não usar `*`, `0.0.0.0/0`, `::/0` ou toda
uma rede compartilhada com containers não confiáveis. IPs de tarefas Swarm
podem mudar; uma rede dedicada permite configurar um CIDR restrito e estável,
caso suportado pela instalação. Essa configuração depende da infraestrutura e
não pode ser inferida do repositório.

O proxy deve preservar o Host público e normalizar os cabeçalhos encaminhados,
sem aceitar esquema ou IP arbitrários enviados pelo cliente. O Uvicorn lê
`FORWARDED_ALLOW_IPS` do ambiente; ver a
[documentação de proxies do Uvicorn](https://uvicorn.dev/deployment/#proxies-and-forwarded-headers).
Não fornecer variáveis `IBD_DB_*`, `IBD_SQLITE_PATH`, SFTP ou chaves SSH.
Desabilitar geração de arquivo `.env` no contexto pelo Easypanel; as variáveis
de autenticação devem ser usadas em runtime. O Dockerfile não declara ARGs
para esses valores e a lista de permissão exclui arquivos `.env`.

Manter um worker e uma réplica nesta etapa porque o limitador de login reside
em memória por processo. Para múltiplas instâncias, avaliar também limitação
de login no proxy. Quando disponíveis, usar filesystem somente leitura, tmpfs
em `/tmp`, sem capabilities adicionais e sem privilégios. O healthcheck da
imagem verifica somente TCP local: não contorna HTTPS nem autenticação; ele
não substitui a verificação funcional pelo domínio.

## Validação executada nesta preparação

- Pytest completo: **588 aprovados, 5 ignorados**, com `--basetemp` exclusivo
  fora do repositório; um aviso de depreciação Starlette/httpx já existente.
- Três testes novos exercitam o middleware real do Uvicorn: proxy explicitamente
  confiável permite HTTPS, login e demo; ausência de confiança e outro peer
  rejeitam o mesmo cabeçalho. HTTP continua rejeitado até pelo proxy confiável.
- `uv lock --check --offline --cache-dir .uv-cache`: 34 pacotes resolvidos,
  sem mudar o lockfile.
- `uv build --wheel --offline`: wheel criado fora do repositório; verificada
  a presença de templates, componentes, CSS e SVG e ausência de bancos/chaves.
- Ruff check, Ruff format --check e git diff --check aprovados. A forma JSON
  de CMD e HEALTHCHECK foi validada localmente.
- Digests Python/uv consultados nos registros públicos; os três índices
  InRelease do snapshot Debian responderam HTTP 200 com metadados assinados.

Docker e Hadolint não estão disponíveis nesta máquina. Não houve build de
imagem, execução Linux ou verificação de camadas; a compatibilidade Docker/
Swarm é baseada no Dockerfile e na documentação, ainda pendente do build real.
Os testes locais Windows não substituem essa etapa. Não houve acesso à VPS,
deploy, conexão SQL Anywhere, consulta real, commit ou push.

Para repetir a validação local Windows, na raiz, sem ensaio conectado:

```powershell
$ibdTestTemp = Join-Path ([System.IO.Path]::GetTempPath()) ('ibd-docker-tests-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp $ibdTestTemp
& .\.venv\Scripts\python.exe -B -m ruff check .
& .\.venv\Scripts\python.exe -B -m ruff format --check .
git diff --check
uv lock --check --offline --cache-dir .uv-cache
```

## Comandos para validar localmente, quando houver Docker Linux

Estes comandos não publicam imagem. Executar na raiz:

```text
uv lock --check --offline --cache-dir .uv-cache
docker build --pull --tag ibd-painel:homologacao-local .
docker image inspect ibd-painel:homologacao-local --format '{{.Config.User}}'
```

O usuário esperado é `10001:10001`. O build precisa alcançar Docker Hub, GHCR,
PyPI e snapshot.debian.org; validar tanto em amd64 quanto em arm64 se ambos
forem alvos reais. Pode-se usar `docker build --check .` adicionalmente onde
o BuildKit instalado oferecer essa opção.

Para um smoke test sem exposição de portas, provisionar as três variáveis
`IBD_WEB_USER`, `IBD_WEB_PASSWORD`, `IBD_WEB_SESSION_SECRET` no ambiente local
com valores sintéticos fortes. Não imprimir os valores. Em seguida:

```text
docker run --detach --name ibd-painel-smoke --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL --security-opt no-new-privileges --env IBD_WEB_USER --env IBD_WEB_PASSWORD --env IBD_WEB_SESSION_SECRET --env FORWARDED_ALLOW_IPS=127.0.0.1 ibd-painel:homologacao-local
docker exec ibd-painel-smoke /app/.venv/bin/python -c "import json,urllib.request; r=urllib.request.Request('http://127.0.0.1:8000/health',headers={'X-Forwarded-Proto':'https'}); data=json.load(urllib.request.urlopen(r,timeout=5)); assert data == {'status':'ok','mode':'demo'}; print('health_demo_ok')"
docker exec ibd-painel-smoke /app/.venv/bin/python -c "import os,pyodbc; from pathlib import Path; assert os.getuid()==10001; assert Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf').is_file(); assert not pyodbc.drivers(); print('runtime_ok')"
docker rm --force ibd-painel-smoke
```

O smoke usa confiança em loopback apenas dentro de um container sem rede,
sem nenhuma porta publicada, para testar o tratamento do esquema encaminhado.
Isso não é a configuração do proxy Easypanel. Aguardar o startup antes de
executar os checks; uma falha deve ser investigada, sem repetição automática.
Não executar `docker inspect` exibindo todo o ambiente, que pode conter segredos.

Depois de um deploy explicitamente autorizado em outra etapa, conferir pelo
domínio HTTPS: `/health` retorna `status=ok` e `mode=demo`, o login funciona,
o cookie tem Secure/HttpOnly/SameSite=Strict e os relatórios PDF funcionam.
Um 403 com "HTTPS obrigatório" indica que o esquema encaminhado não foi
reconhecido; conferir a confiança no peer e os headers do proxy, sem mudar
para `development` ou liberar todos os IPs. Uma verificação HTTP interna pelo
Easypanel também receberá 403: manter o check TCP da imagem ou configurar
uma verificação HTTPS funcional pela borda.

## Auditoria pré-deploy dos cinco arquivos

Parecer: os cinco arquivos estão aptos para commit após a correção abaixo.
Isso aprova a preparação no repositório; o build da imagem Linux e a configuração
do proxy na infraestrutura ainda precisam de validação antes de liberar acesso.
Não foi encontrado motivo para alterar a aplicação ou o Dockerfile nesta auditoria.

Foi comprovado um defeito no `.dockerignore` original: exceções de diretório
como `!src/` também reincluíam seus descendentes. Assim, arquivos arbitrários
que não estivessem na lista de bloqueio final poderiam entrar no contexto e no
pacote. A correção reexclui os filhos de cada diretório permitido antes das
exceções específicas de extensão. A semântica está na implementação oficial do
[matcher do Moby](https://github.com/moby/patternmatcher/blob/v0.6.0/patternmatcher.go).

O matcher oficial `moby/patternmatcher v0.6.0`, incluindo seu leitor de
ignorefile, foi executado localmente em um diretório temporário. Um Go portátil
teve o SHA256 conferido antes de executar; não foi instalado globalmente nem
adicionado ao repositório. O teste cobriu 24 caminhos sintéticos e os 33 arquivos
de código/assets necessários, além dos diretórios de travessia. Três exemplos
foram incluídos antes e excluídos depois da correção:

```text
src/integracao_bd_dominio/customer-export.json
src/integracao_bd_dominio/templates/customer-export.csv
src/integracao_bd_dominio/static/brand/archive.zip
```

Nenhum desses arquivos foi criado com dados reais; são somente entradas do
matcher. Os metadados do projeto, módulos Python, templates, CSS e SVG continuam
incluídos. O teste também confirmou exclusão de `.env`, chaves, bancos,
snapshots, `.git`, `.venv`, caches e outro pacote colocado em `src`.

| Item auditado | Parecer e evidência |
| --- | --- |
| Python, uv e lock | Python 3.12.14/uv 0.12.16 por digest; lock válido, sem atualização; sync com `--locked --no-dev --no-editable`. |
| Dependências HTTP e sessões | FastAPI, Starlette, Jinja2/MarkupSafe, itsdangerous e python-multipart constam no lock e são instalados na `.venv` copiada. |
| PDFs | ReportLab/Pillow no lock; DejaVu instalada no caminho lido por `_font()`; geração é em memória. |
| Uvicorn e dependências nativas | Uvicorn, click, h11 e dependências compiladas têm wheels compatíveis no lock; libstdc++6/libodbc2 disponíveis na base comum dos estágios. |
| Permissões | UID/GID 10001; código instalado pertence a root; leitura/execução esperadas sob permissões padrão, sem necessidade de escrever em `/app`; `/tmp` disponível para temporários. Confirmar permissões efetivas no smoke Linux. |
| Contexto e assets | Lista de permissão corrigida e verificada com o matcher; templates e estáticos necessários preservados. |
| Inicialização | CMD exec-form, factory correta, um worker, `0.0.0.0:8000`, SIGTERM; não há script de entrada ou serviço auxiliar. |
| Ambiente e dados | `production` exige HTTPS e cookie Secure; `demo` usa somente DemoSource, sem consultas ou arquivos operacionais. |
| Proxy/Swarm | Confiança vazia por padrão; não há confiança irrestrita. Configurar peer real do Traefik, manter Host e TLS na borda, sem publicar porta 8000. |
| Processos e isolamento | Somente painel iniciado; não há chamada de extrator, sender, SFTP ou scheduler. Limites de recursos, rede dedicada, filesystem read-only e restrição de capabilities dependem das opções de execução no Easypanel. |

Os 13 pacotes verificados diretamente — FastAPI, Starlette, Jinja2, MarkupSafe,
itsdangerous, python-multipart, ReportLab, Pillow, Uvicorn, h11, click,
pydantic-core e pyodbc — têm wheels universais ou CPython 3.12/manylinux para
amd64 e arm64 no lock. A disponibilidade declarada no lock e o empacotamento
local não comprovam a instalação Linux; o build/smoke continua obrigatório.

A validação desta auditoria repetiu a suíte completa: **588 aprovados, 5
ignorados**, com basetemp exclusivo fora do repositório e o mesmo aviso
Starlette/httpx. Ruff check, Ruff format --check, git diff --check e validação
explícita de whitespace dos cinco arquivos passaram: sem espaços finais,
com newline final, UTF-8 sem BOM e sem NUL. A verificação explícita inclui os
três arquivos novos, que `git diff --check` ainda não acompanha.

Falhas operacionais ainda possíveis: download indisponível nos registros/PyPI/
snapshot Debian, arquitetura fora dos alvos verificados, autenticação ausente,
segredo rejeitado ou erro de confiança/headers do proxy. Um healthcheck TCP
saudável não detecta um 403 por HTTPS/proxy nem valida login/PDF. Na VPS
compartilhada, aplicar limites de CPU/memória e isolamento de rede conforme a
capacidade disponível; UID não privilegiado sozinho não impõe esses limites.
Atualizações de segurança exigem revisar os insumos fixados.

Arquivos aptos para commit: `Dockerfile`, `.dockerignore`,
`docs/homologacao-easypanel.md`, `README.md` e `tests/test_web_security.py`.
Nesta auditoria, apenas `.dockerignore` e esta documentação receberam ajustes;
os outros três foram revisados e preservados. Não houve alteração de
credenciais, acesso à VPS/SQL Anywhere, deploy, commit ou push.
