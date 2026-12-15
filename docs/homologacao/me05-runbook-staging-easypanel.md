# ME-05 — Runbook de implantação manual no staging (Easypanel)

Executado pelo operador, como `root` na VPS de **staging** (nunca produção). Dados exclusivamente sintéticos. CD permanece desabilitado; nada aqui retoma DEVOPS-05.

| Item | Valor |
|---|---|
| SHA candidato | `a4db20d65b210f4baf0b0729812eedd08d563019` |
| Imagem candidata | `ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:fd2c4a1a1f55a2e2942da4eb926c4f1e9829ff4701e427c89771129debb0c70c` |
| Imagem baseline (rollback) | `ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636` |
| Projeto Compose (Easypanel) | `sped-c170-fixer_ibd-staging` (confirmado na Fase A) |
| Empresas sintéticas | 1 Empresa Alfa · 2 Empresa Beta · 3 Empresa Gama (**empresa 6 fora do escopo**) |
| Usuários | `staging-admin` (admin; 1,2,3) · `staging-alfa` (1) · `staging-beta-gama` (2,3) · `staging-noscope` (nenhuma) |

> **Revisão pós-homologação (commit `4d3dc24`, branch `feature/multiempresa`).** A homologação S1–S9/D.6/D.7 foi concluída com variáveis exportadas manualmente, pois o Easypanel não aplicou a interpolação do Compose. A configuração agora é **persistente no repositório**: `deploy/staging/compose.easypanel.yml` traz como imagem padrão a candidata `fd2c4a1a…` e `IBD_IMPORT_COMPANIES: "1,2,3"` literal no importer. **O repositório Git é a única fonte de configuração**: não cole o Compose manualmente no Easypanel nem dependa de variáveis de ambiente para imagem/escopo. Para aplicar: Easypanel → serviço → *Deploy* a partir de `feature/multiempresa` (pull do repositório) e prove com `stg_effective "$CAND" "1,2,3"` (sem variáveis exportadas). As seções abaixo foram preservadas como registro do procedimento homologado; os passos C.1/C.2/D.3 que mencionam variáveis do Easypanel valem apenas como contingência.

Regras gerais: pare no primeiro `FALHA`/`ERRO`; não prossiga com critério não atendido. Nenhum comando imprime segredos; não use `cat` em `machine.json`, `.env` ou arquivos de senha. Senhas são lidas com `read -rs` e repassadas aos containers por nome de variável (`-e VAR`), nunca como valor na linha de comando.

Scripts existentes reaproveitados: `scripts/devops/init_staging_a1.py --verify-only` (permissões A1 + integridade SQLite), `scripts/devops/verify_deployed_staging.py` (homologação do staging implantado), e as constantes de `smoke_a1_compose.py`/`smoke_me05_multicompany.py` (proxy TLS, publicação, inspeção, custódia e login web). Não há script novo no repositório.

---

## Fase A — Preparação e inventário (somente leitura)

### A.0 Na estação de trabalho (não na VPS)

```bash
cd /c/Projetos/integracao-bd-dominio
SHA=a4db20d65b210f4baf0b0729812eedd08d563019
git archive --format=tar.gz -o "ibd-me05-$SHA.tgz" "$SHA" scripts/devops deploy
sha256sum "ibd-me05-$SHA.tgz"        # anote o hash
scp "ibd-me05-$SHA.tgz" root@<VPS_STAGING>:/root/
```

### A.1 Na VPS: pacote, biblioteca de funções e variáveis

```bash
SHA=a4db20d65b210f4baf0b0729812eedd08d563019
sha256sum "/root/ibd-me05-$SHA.tgz"   # deve coincidir com o hash anotado em A.0
install -d -m 0700 /opt/ibd-staging/src /root/ibd-staging-backups /root/ibd-stg-work
tar -xzf "/root/ibd-me05-$SHA.tgz" -C /opt/ibd-staging/src

cat > /root/ibd-stg-lib.sh <<'LIB'
export P=sped-c170-fixer_ibd-staging
export SRC=/opt/ibd-staging/src
export WORK=/root/ibd-stg-work
export BK_ROOT=/root/ibd-staging-backups
export NET=ibd-staging-proxy
export BASE=ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636
export CAND=ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:fd2c4a1a1f55a2e2942da4eb926c4f1e9829ff4701e427c89771129debb0c70c
export VOLS="ibd-staging-receiver ibd-staging-custody ibd-staging-inbox ibd-staging-ingestion ibd-staging-receipts ibd-staging-panel ibd-staging-identity ibd-staging-backups ibd-staging-identity-backups ibd-staging-machine-secret"
R0="docker run --rm --pull=never --network none --user 0:0"
# Variáveis de ambiente do shell NÃO podem mascarar a configuração do Easypanel:
unset IBD_IMAGE IBD_IMPORT_COMPANIES

stg_discover() {   # descobre arquivos/diretório reais do Compose pelo Easypanel (labels do Compose)
  local cid f
  cid=$(docker ps -aq --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=web" | head -1)
  [ -n "$cid" ] || { echo "ERRO: container web do projeto $P não encontrado"; return 1; }
  WD=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$cid")
  CF=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$cid")
  CFARGS=""; for f in ${CF//,/ }; do CFARGS="$CFARGS -f $f"; done
  export WD CF CFARGS
  echo "WD=$WD"; echo "CF=$CF"
}
stg_dc() { docker compose -p "$P" --project-directory "$WD" $CFARGS "$@"; }

stg_writers() {    # containers em execução que montam algum volume de staging
  local v; for v in $VOLS; do docker ps --filter "volume=$v" --format '{{.Names}} ({{.Image}})'; done | sort -u
}
stg_stop() {       # para tudo do projeto (inclui execuções avulsas) e confirma ausência de escritores
  docker ps -q --filter "label=com.docker.compose.project=$P" | xargs -r docker stop -t 30
  [ -z "$(stg_writers)" ] && echo "OK: nenhum container usa os volumes de staging" || { echo "ERRO: ainda há escritores:"; stg_writers; return 1; }
}
stg_health() {
  local svc cid st ports
  for svc in https-receiver web; do
    cid=$(docker ps -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=$svc" | head -1)
    [ -n "$cid" ] || { echo "ERRO: $svc não está em execução"; return 1; }
    st=$(docker inspect -f '{{.State.Health.Status}}' "$cid"); ports=$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$cid")
    echo "$svc health=$st ports=$ports image=$(docker inspect -f '{{.Config.Image}}' "$cid")"
    [ "$st" = healthy ] && { [ "$ports" = "{}" ] || [ "$ports" = null ]; } || { echo "FALHA: $svc"; return 1; }
  done
  echo "rede $NET internal=$(docker network inspect $NET -f '{{.Internal}}') (esperado true)"
}
stg_effective() {  # prova que IBD_IMAGE e IBD_IMPORT_COMPANIES do Easypanel são os valores EFETIVOS do Compose
  local want_img="$1" want_scope="$2" imgs line svc cid got
  stg_discover >/dev/null || return 1
  imgs=$(stg_dc --profile importer --profile maintenance config --images | sort -u)
  if [ "$imgs" = "$want_img" ]; then echo "OK Compose resolve imagem única: $want_img"
  else echo "FALHA imagens resolvidas pelo Compose:"; echo "$imgs"; return 1; fi
  line=$(stg_dc --profile importer run --rm --no-deps --entrypoint env importer 2>/dev/null | grep -E '^IBD_IMPORT_COMPANIES=')
  if [ "$line" = "IBD_IMPORT_COMPANIES=$want_scope" ]; then echo "OK ambiente efetivo do importer: $line"
  else echo "FALHA importer: '$line' (esperado IBD_IMPORT_COMPANIES=$want_scope)"; return 1; fi
  for svc in https-receiver web; do
    cid=$(docker ps -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=$svc" | head -1)
    [ -n "$cid" ] || continue
    got=$(docker inspect -f '{{.Config.Image}}' "$cid")
    [ "$got" = "$want_img" ] && echo "OK $svc em execução com $got" || { echo "FALHA $svc em execução com $got"; return 1; }
  done
}

stg_backup() {     # $1 = rótulo; exige serviços parados; preserva dono/modo/ACL (numérico), sem imprimir conteúdo
  local label="$1" dir v
  [ -z "$(stg_writers)" ] || { echo "ERRO: há escritores ativos (rode stg_stop):"; stg_writers; return 1; }
  dir="$BK_ROOT/$(date -u +%Y%m%dT%H%M%SZ)-$label"
  install -d -m 0700 "$BK_ROOT" "$dir"
  docker ps -a --filter "label=com.docker.compose.project=$P" --format '{{.Names}} {{.Image}} {{.Status}}' > "$dir/containers.txt"
  for v in $VOLS; do
    $R0 --read-only -v "$v":/v:ro -v "$dir":/out "$BASE" sh -c \
      "umask 077; tar --numeric-owner --acls --xattrs -C /v -cpf /out/$v.tar . && find /v -printf '%U:%G %m %y %P\n' | LC_ALL=C sort > /out/$v.find" \
      || { echo "ERRO: backup de $v"; return 1; }
  done
  ( cd "$dir" && sha256sum ./*.tar ./*.find > SHA256SUMS && chmod 0600 SHA256SUMS ./*.tar ./*.find containers.txt )
  echo "$dir" > "$BK_ROOT/LAST_$label"; echo "BACKUP_DIR=$dir"
}
stg_backup_verify() {  # $1 = diretório do backup: hashes, listagem tar, dono/modo idênticos ao volume e quick_check SQLite
  local dir="$1" x v
  ( cd "$dir" && sha256sum -c SHA256SUMS ) || { echo "FALHA: SHA256SUMS"; return 1; }
  x=$(mktemp -d /root/ibd-stg-verify.XXXXXX); chmod 0700 "$x"
  for v in $VOLS; do
    mkdir "$x/$v"; tar --numeric-owner -xpf "$dir/$v.tar" -C "$x/$v" || { echo "FALHA: extração de $v"; rm -rf "$x"; return 1; }
    if diff <(find "$x/$v" -printf '%U:%G %m %y %P\n' | LC_ALL=C sort) "$dir/$v.find" >/dev/null; then echo "OK $v: dono/modo/ACL idênticos ao volume"
    else echo "FALHA $v: dono/modo divergentes"; rm -rf "$x"; return 1; fi
  done
  $R0 -v "$x":/x:ro "$BASE" python -c "
import glob, json, sqlite3
for pat in ('ibd-staging-panel/painel.sqlite3', 'ibd-staging-identity/identity.sqlite3', 'ibd-staging-ingestion/state.sqlite3'):
    for f in glob.glob('/x/' + pat):
        c = sqlite3.connect('file:%s?mode=ro&immutable=1' % f, uri=True)
        r = c.execute('PRAGMA quick_check').fetchone()[0]; print('quick_check', pat, r); assert r == 'ok'
m = json.load(open('/x/ibd-staging-machine-secret/machine.json'))
print('machine.json legível: sender=%s key_id=%s empresas=%s' % (m['sender'], m['key_id'], sorted(m['companies'])))
" || { rm -rf "$x"; return 1; }
  rm -rf "$x"; echo "BACKUP_VERIFICADO=PASS ($dir)"
}
stg_restore() {    # $1 = diretório do backup; exige serviços parados; confere dono/modo após restaurar
  local dir="$1" v
  [ -z "$(stg_writers)" ] || { echo "ERRO: há escritores ativos (rode stg_stop):"; stg_writers; return 1; }
  ( cd "$dir" && sha256sum -c SHA256SUMS ) || return 1
  for v in $VOLS; do
    $R0 -v "$v":/v -v "$dir":/in:ro "$BASE" sh -c \
      "find /v -mindepth 1 -delete && tar --numeric-owner --acls --xattrs -xpf /in/$v.tar -C /v && find /v -printf '%U:%G %m %y %P\n' | LC_ALL=C sort > /tmp/now && diff /tmp/now /in/$v.find" \
      && echo "OK restaurado: $v" || { echo "ERRO: restauração de $v"; return 1; }
  done
  echo "RESTAURACAO=PASS ($dir)"
}

stg_inventory() {  # somente leitura; não imprime segredos
  echo "== containers"; docker ps -a --filter "label=com.docker.compose.project=$P" --format '{{.Names}}  {{.Image}}  {{.Status}}'
  echo "== credencial (não secreta)"
  $R0 -v ibd-staging-machine-secret:/machine:ro "$BASE" python -c "import json;m=json.load(open('/machine/machine.json'));print('sender',m['sender'],'key_id',m['key_id'],'empresas',sorted(m['companies']))"
  echo "== identidade"
  $R0 -v ibd-staging-identity:/identity:ro "$BASE" python -c "
import sqlite3
c = sqlite3.connect('file:/identity/identity.sqlite3?mode=ro&immutable=1', uri=True)
for r in c.execute('select u.login, u.administrator, u.active, coalesce((select group_concat(company_id) from user_company_permissions where user_id=u.id),\"-\"), coalesce((select group_concat(module) from user_module_permissions where user_id=u.id),\"-\") from users u order by u.login'):
    print('login=%s admin=%s ativo=%s empresas=%s modulos=%s' % r)"
  echo "== painel"; stg_panel "$BASE"
}
stg_panel() {      # $1 = imagem (padrão candidata); lê o painel somente leitura
  [ -f "$WORK/inspect.py" ] || { echo "ERRO: rode stg_glue_files antes"; return 1; }
  docker run --rm --pull=never --network none --user 10001:10001 -v ibd-staging-panel:/panel:ro -i "${1:-$CAND}" python - < "$WORK/inspect.py" | sed -n 's/^PANEL=//p' | python3 -m json.tool
}
stg_glue_files() { # extrai (sem alterar) as constantes dos scripts existentes para arquivos de trabalho
  ( cd "$SRC" && python3 - <<'PY'
import os, pathlib, sys
sys.path.insert(0, 'scripts/devops')
import smoke_me05_multicompany as m, smoke_a1_compose as a
w = pathlib.Path(os.environ['WORK'])
send = m.SEND_SCRIPT
assert send.count('sender_id="synthetic"') == 1 and send.count('key_id="smoke-key"') == 1
(w / 'send.py').write_text(send.replace('sender_id="synthetic"', 'sender_id="staging-synthetic"').replace('key_id="smoke-key"', 'key_id="staging-key-01"'))
(w / 'inspect.py').write_text(m.INSPECT_SCRIPT); (w / 'custody.py').write_text(m.CUSTODY_SCRIPT)
(w / 'web.py').write_text(m.WEB_SCRIPT); (w / 'tlsproxy.py').write_text(a.TLS_PROXY_SCRIPT)
print('arquivos de trabalho gerados em', w)
PY
  )
}
LIB
bash -n /root/ibd-stg-lib.sh && echo "lib: sintaxe ok"
source /root/ibd-stg-lib.sh
```

### A.2 Imagens (GHCR somente leitura) e descoberta do Compose

```bash
source /root/ibd-stg-lib.sh
docker pull "$BASE"; docker pull "$CAND"
docker image inspect "$CAND" -f '{{index .RepoDigests 0}}'    # deve ser exatamente $CAND
stg_discover                                                  # anote WD e CF
```

### A.3 Validar que o Compose implantado contém a passagem de `IBD_IMPORT_COMPANIES`

```bash
source /root/ibd-stg-lib.sh; stg_discover
grep -c 'IBD_IMPORT_COMPANIES' ${CF//,/ }                     # esperado >= 1 em algum arquivo
diff "${CF%%,*}" "$SRC/deploy/staging/compose.easypanel.yml"  # esperado: nenhuma diferença (ou só a linha IBD_IMPORT_COMPANIES / default de imagem)
```
Se o Compose implantado não tiver `IBD_IMPORT_COMPANIES` no serviço `importer`, **pare**: atualize o Compose do serviço no Easypanel com o arquivo `deploy/staging/compose.easypanel.yml` do SHA (editor do serviço) e repita A.3.

### A.4 Inventário e saúde do estado atual (baseline)

```bash
source /root/ibd-stg-lib.sh; stg_glue_files
stg_inventory | tee /root/ibd-stg-inventario-A.txt            # sem segredos
python3 "$SRC/scripts/devops/init_staging_a1.py" --image "$BASE" --verify-only   # STAGING_A1_VERIFY=PASS
stg_health
```
**Critério da Fase A:** hashes conferem; Compose com `IBD_IMPORT_COMPANIES`; `STAGING_A1_VERIFY=PASS`; serviços saudáveis, sem portas publicadas e rede `internal=true`. Anote no inventário as empresas da credencial e os usuários atuais. **Se a credencial listar a empresa 6 ou outras, comunique antes da Fase D** (a Fase D define exatamente `[1,2,3]`).

---

## Fase B — Parada, backup e validação do backup (obrigatório)

### B.1 Parar todos os escritores

1. No Easypanel: serviço `sped-c170-fixer / ibd-staging` → **Stop**. Suspenda qualquer produtor sintético que publique no receiver.
2. Na VPS:

```bash
source /root/ibd-stg-lib.sh; stg_discover >/dev/null
stg_stop        # deve imprimir: OK: nenhum container usa os volumes de staging
```

### B.2 Backup e verificação

```bash
source /root/ibd-stg-lib.sh
stg_backup pre-upgrade                                       # BACKUP_DIR=/root/ibd-staging-backups/<ts>-pre-upgrade
stg_backup_verify "$(cat $BK_ROOT/LAST_pre-upgrade)"         # BACKUP_VERIFICADO=PASS
ls -l "$(cat $BK_ROOT/LAST_pre-upgrade)"                     # arquivos 0600 root:root; dir 0700
```
**Critério da Fase B:** `BACKUP_VERIFICADO=PASS` (hashes, dono/modo/ACL idênticos, `quick_check ok`, credencial legível). Guarde uma cópia **fora** da VPS (o backup local não cobre perda da VPS).

---

## Fase C — Trocar a imagem, comportamento legado (sem ativar o escopo)

### C.1 Easypanel

**(Histórico — procedimento homologado com variáveis.)** Serviço → **Environment**: `IBD_IMAGE=ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:fd2c4a1a1f55a2e2942da4eb926c4f1e9829ff4701e427c89771129debb0c70c`; `IBD_IMPORT_COMPANIES` **vazio ou ausente**. **Com o Compose persistente (`4d3dc24`) não há modo legado via variável**: o importer resolve `1,2,3` mesmo sem variáveis; para uma Fase C legada seria necessário um Compose anterior (`a4db20d`). → **Deploy** (nunca marque remoção de volumes).

### C.2 Provar que o Compose aplicou os valores

```bash
source /root/ibd-stg-lib.sh
stg_effective "$CAND" ""      # exige: imagem única = $CAND em config e nos containers; importer com IBD_IMPORT_COMPANIES= (vazio)
stg_health
```
Se `stg_effective` falhar (por exemplo, ainda mostrar o digest antigo), **o Easypanel não aplicou a variável**: não prossiga; use o fallback abaixo.

> **Fallback (variável não aplicada):** já incorporado ao repositório no commit `4d3dc24` (digest candidato como default de `image:` e escopo literal). Não edite o Compose no editor do Easypanel: atualize pelo repositório.

### C.3 Homologação do staging implantado (script existente, modo legado)

```bash
source /root/ibd-stg-lib.sh; stg_discover >/dev/null
export IBD_STAGING_MACHINE_HEX=$($R0 -v ibd-staging-machine-secret:/machine:ro "$BASE" python -c "import json;print(json.load(open('/machine/machine.json'))['secret_hex'])")
read -rsp "Senha de staging-admin: " IBD_STAGING_WEB_PASS; echo; export IBD_STAGING_WEB_PASS
python3 "$SRC/scripts/devops/verify_deployed_staging.py" --compose-project "$P" --compose-file "${CF%%,*}" --network "$NET"
unset IBD_STAGING_MACHINE_HEX IBD_STAGING_WEB_PASS
```
Esperado: `DEPLOYED_HEALTH_AND_PORTS=PASS`, `DEPLOYED_NETWORK_ISOLATION=PASS`, `DEPLOYED_IMPORTER_RUN=PASS`, `WEB_PERSISTENT_A1_SMOKE=PASS`, `DEPLOYED_STAGING_HOMOLOGATION=PASS` (importação legada: o painel passa a conter as empresas sintéticas 1 e 2 do script).

**Critério da Fase C:** `stg_effective` PASS e `DEPLOYED_STAGING_HOMOLOGATION=PASS`. Se falhar → **Rollback**.

---

## Fase D — Ativar o escopo multiempresa sintético (1,2,3)

### D.0 Parar, novo backup e verificação (ponto de retorno para o estado da Fase C)

```bash
source /root/ibd-stg-lib.sh; stg_discover >/dev/null
# Easypanel: Stop do serviço; depois:
stg_stop
stg_backup pre-escopo && stg_backup_verify "$(cat $BK_ROOT/LAST_pre-escopo)"
```

### D.1 Credencial do receiver: empresas `[1,2,3]` (dono e modo preservados; segredo não é impresso)

```bash
source /root/ibd-stg-lib.sh
cat > "$WORK/cred.py" <<'PY'
import json, os
p = "/machine/machine.json"; st = os.stat(p)
d = json.load(open(p))
print("antes: sender=%s key_id=%s empresas=%s" % (d["sender"], d["key_id"], sorted(d["companies"])))
d["companies"] = [1, 2, 3]
tmp = p + ".new"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); os.write(fd, json.dumps(d).encode()); os.close(fd)
os.chown(tmp, st.st_uid, st.st_gid); os.chmod(tmp, 0o600); os.replace(tmp, p)
s2 = os.stat(p)
print("depois: empresas=%s dono=%d:%d modo=%o" % (sorted(json.load(open(p))["companies"]), s2.st_uid, s2.st_gid, s2.st_mode & 0o777))
PY
$R0 -v ibd-staging-machine-secret:/machine -i "$CAND" python - < "$WORK/cred.py"
# esperado: depois: empresas=[1, 2, 3] dono=10003:10003 modo=600
```

### D.2 Usuários e escopos (IdentityStore, mesma API do painel; senhas de usuários novos pela variável, não pela linha de comando)

```bash
source /root/ibd-stg-lib.sh
cat > "$WORK/users.py" <<'PY'
import os
from integracao_bd_dominio.identity_store import IdentityStore
s = IdentityStore("/identity/identity.sqlite3")
admin = s.get_by_login("staging-admin")
assert admin is not None, "staging-admin inexistente"
for c in (1, 2, 3):
    s.change_permission(admin.id, admin.id, company=c, grant=True)
for login, comps in (("staging-alfa", (1,)), ("staging-beta-gama", (2, 3)), ("staging-noscope", ())):
    u = s.get_by_login(login) or s.create_user(admin.id, login, os.environ["IBD_STG_USERS_PASS"])
    for m in ("vacations", "asos"):
        s.change_permission(admin.id, u.id, module=m, grant=True)
    for c in comps:
        s.change_permission(admin.id, u.id, company=c, grant=True)
print("usuarios ok")
PY
read -rsp "Senha para os usuários NOVOS (staging-alfa/beta-gama/noscope; mín. 12 caracteres): " IBD_STG_USERS_PASS; echo; export IBD_STG_USERS_PASS
docker run --rm --pull=never --network none --user 10001:10001 -e IBD_STG_USERS_PASS -v ibd-staging-identity:/identity -i "$CAND" python - < "$WORK/users.py"
$R0 -v ibd-staging-identity:/identity:ro "$CAND" python -c "
import sqlite3
c = sqlite3.connect('file:/identity/identity.sqlite3?mode=ro&immutable=1', uri=True)
for r in c.execute('select u.login, u.administrator, coalesce((select group_concat(company_id) from user_company_permissions where user_id=u.id),\"-\") from users u order by u.login'): print(r)"
# esperado: staging-admin 1,2,3 · staging-alfa 1 · staging-beta-gama 2,3 · staging-noscope -  (sem empresa 6)
```
Usuários já existentes mantêm a senha atual (somente permissões são aplicadas).

### D.3 Easypanel: ativar o escopo e provar que foi aplicado

**Com o Compose persistente:** nenhuma variável é necessária; faça *Deploy* a partir do repositório (`feature/multiempresa`, commit `4d3dc24` ou posterior). O receiver reinicia e relê a credencial. (Histórico: na homologação usou-se `IBD_IMPORT_COMPANIES=1,2,3` exportado.)

```bash
source /root/ibd-stg-lib.sh
stg_effective "$CAND" "1,2,3"     # sem variáveis exportadas; imagem única + IBD_IMPORT_COMPANIES=1,2,3 efetivos no importer
stg_health
```
Se falhar, o Easypanel não está usando o Compose do repositório (arquivo/branch/commit incorretos): não publique nada; confira em `stg_discover` o `CF` e `diff "${CF%%,*}" "$SRC/deploy/staging/compose.easypanel.yml"` (com o `$SRC` do commit atual) ou faça Rollback.

### D.4 Preparar o publicador sintético (proxy TLS temporário na rede interna de staging)

```bash
source /root/ibd-stg-lib.sh; stg_glue_files
( cd "$SRC" && python3 -c "
import os, pathlib, sys
sys.path.insert(0, 'scripts/devops')
from a1_common import create_tls
d = pathlib.Path(os.environ['WORK']) / 'tls'; d.mkdir(exist_ok=True); create_tls(d)
(d / 'proxy.py').write_text((pathlib.Path(os.environ['WORK']) / 'tlsproxy.py').read_text())" )
docker run -d --name ibd-stg-tlsproxy --pull=never --read-only --cap-drop ALL --security-opt no-new-privileges \
  --network "$NET" --network-alias ibd-smoke-proxy \
  --mount "type=bind,source=$WORK/tls,target=/tls,readonly" "$CAND" python /tls/proxy.py
export IBD_A1_MACHINE_HEX=$($R0 -v ibd-staging-machine-secret:/machine:ro "$CAND" python -c "import json;print(json.load(open('/machine/machine.json'))['secret_hex'])")

stg_publish() {   # $1 = JSON das empresas; $2 = generated_at ISO UTC (padrão: agora)
  local gen="${2:-$(date -u +%Y-%m-%dT%H:%M:%S.%6N+00:00)}"
  docker run --rm --pull=never --network "$NET" -e IBD_A1_MACHINE_HEX \
    -e "IBD_ME05_SPECS=[{\"generated_at\":\"$gen\",\"companies\":$1}]" \
    --mount "type=bind,source=$WORK/tls,target=/tls,readonly" -i "$CAND" python - < "$WORK/send.py"
  echo "generated_at=$gen"
}
stg_import()  { stg_dc --profile importer run --rm --no-deps importer; }   # usa o ambiente efetivo do Easypanel
stg_custody() { docker run --rm --pull=never --network none --user 10002:10002 -v ibd-staging-custody:/custody:ro -i "$CAND" python - < "$WORK/custody.py" | sed -n 's/^CUSTODY=//p' | python3 -m json.tool; }
```

### D.5 Cenários (cada passo: publicar → importar → conferir)

Use `sleep 2` entre passos (cada `generated_at` precisa ser posterior ao anterior).

| # | Comando | Resultado esperado |
|---|---|---|
| S1 três empresas | `stg_publish '{"1":{"name":"Empresa Alfa"},"2":{"name":"Empresa Beta"},"3":{"name":"Empresa Gama"}}'; sleep 2; stg_import; stg_panel` | importados: 1; empresas 1,2,3 com esses nomes; funcionários `1:Pessoa 1-1`, `2:Pessoa 2-1`, `3:Pessoa 3-1` (IDs locais iguais, dados separados); `state` com 1,2,3. **Anote `state["2"]`** |
| S2 falha isolada na 2 | `sleep 2; stg_publish '{"1":{"name":"Empresa Alfa v2"},"3":{"name":"Empresa Gama v2"}}'; sleep 2; stg_import; stg_panel` | importados: 1; nomes 1 e 3 v2, **2 inalterada**; `state["2"]` **idêntico ao anotado em S1** (data da última atualização válida não avança) |
| S3 recuperação | `sleep 2; stg_publish '{"2":{"name":"Empresa Beta v2"}}'; sleep 2; stg_import; stg_panel` | importados: 1; 2 = Beta v2; 1 e 3 intactas; `state["2"]` novo |
| S4 empresa vazia | `sleep 2; stg_publish '{"3":{"name":"Empresa Gama v2","employees":0}}'` (**anote o `generated_at` impresso = `TS4`**); `sleep 2; stg_import; stg_panel` | importados: 1; empresa 3 sem funcionários; 1 e 2 mantêm os seus; empresas continuam 1,2,3 |
| S5 fora do escopo | `stg_publish '{"4":{"name":"Fora do escopo"}}'` | **o publicador falha** (receiver rejeita empresa fora da credencial; código de saída ≠ 0); `stg_import` → importados: 0; painel inalterado |
| S6 snapshot antigo | `stg_publish '{"1":{"name":"Empresa Alfa ANTIGA"}}' "$(date -u -d '-3 hours' +%Y-%m-%dT%H:%M:%S.%6N+00:00)"; stg_import; stg_custody` | importados: 0; custódia mostra `superseded`; painel inalterado |
| S7 conflito (mesma data, conteúdo diferente) | `stg_publish '{"3":{"name":"Empresa Gama CONFLITO","employees":0}}' "<TS4>"; stg_import; stg_custody` | importados: 0; custódia `rejected` com `company_content_conflict`; painel inalterado |
| S8 reprocesso | `stg_import; stg_panel` | importados: 0; estado idêntico ao do fim de S7 |
| S9 repovoar a 3 (para a UI) | `sleep 2; stg_publish '{"3":{"name":"Empresa Gama"}}'; sleep 2; stg_import` | importados: 1; empresa 3 com `3:Pessoa 3-1` |

Saída do importer: linha `Snapshots novos importados: N`. `stg_panel` imprime JSON (`companies`, `employees`, `state`).

### D.6 Interface autenticada e isolamento por usuário

```bash
source /root/ibd-stg-lib.sh
stg_web() {   # $1 = login, $2 = NOME da variável com a senha, $3 = empresas esperadas (csv; vazio = nenhuma)
  local cid; cid=$(docker ps -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=web" | head -1)
  local paths='["/","/?company=1","/?company=2","/?company=3","/vacations","/vacations?company=1","/vacations?company=2","/vacations?company=3","/asos?company=1","/asos?company=2","/asos?company=3","/vacations.pdf?company=2","/asos.pdf?company=1","/vacations?company=1&company=2","/asos?company=99"]'
  IBD_A1_WEB_PASS="${!2}" docker run --rm --pull=never --network "container:$cid" -e IBD_A1_WEB_PASS -e "IBD_ME05_LOGIN=$1" \
    -e "IBD_ME05_PATHS=$paths" -i "$CAND" python - < "$WORK/web.py" | sed -n 's/^WEB=//p' | python3 -c '
import sys, json, base64, re
exp = sorted(int(x) for x in sys.argv[1].split(",") if x)
d = json.load(sys.stdin); seen = set()
for p, v in d.items():
    if p == "login": continue
    raw = base64.b64decode(v["data"])
    if raw.startswith(b"%PDF"): kind, ids = "pdf", set()
    else: kind, ids = "html", {int(x) for x in re.findall(r"Pessoa (\d)-1", raw.decode("utf-8", "replace"))}
    seen |= ids; print("%4s %-4s %-44s empresas=%s" % (v["status"], kind, p, sorted(ids)))
ok = d["login"] == 303 and sorted(seen) == exp
print("RESULTADO", "PASS" if ok else "FAIL", "login=", d["login"], "visto=", sorted(seen), "esperado=", exp)
sys.exit(0 if ok else 1)' "$3"
}
read -rsp "Senha de staging-admin: " IBD_STAGING_WEB_PASS; echo; export IBD_STAGING_WEB_PASS
stg_web staging-admin      IBD_STAGING_WEB_PASS "1,2,3"
stg_web staging-alfa       IBD_STG_USERS_PASS   "1"
stg_web staging-beta-gama  IBD_STG_USERS_PASS   "2,3"
stg_web staging-noscope    IBD_STG_USERS_PASS   ""
```
Esperado: os quatro `RESULTADO PASS`. As URLs de empresas fora do escopo do usuário (`?company=…`, `company=99`, parâmetro duplicado) não devem exibir `Pessoa N-1` de empresa alheia; PDFs devem devolver 200 (`pdf`).

### D.7 Limpeza e critério da Fase D

```bash
source /root/ibd-stg-lib.sh
docker rm -f ibd-stg-tlsproxy; rm -rf "$WORK/tls" "$WORK/cred.py" "$WORK/users.py"
unset IBD_A1_MACHINE_HEX IBD_STG_USERS_PASS IBD_STAGING_WEB_PASS
python3 "$SRC/scripts/devops/init_staging_a1.py" --image "$CAND" --verify-only   # STAGING_A1_VERIFY=PASS
stg_health
```
**Critério da Fase D:** `stg_effective "$CAND" "1,2,3"` PASS; S1–S9 conforme a tabela; quatro `stg_web` PASS; `STAGING_A1_VERIFY=PASS`; serviços saudáveis. Qualquer falha → **Rollback**.

---

## Rollback (restauração do backup é obrigatória)

Não basta trocar o digest: o importer da imagem anterior sobrescreve o painel inteiro e apagaria as demais empresas. **Nunca** reabilite o importer antigo sobre um painel que já recebeu dados multiempresa sem restaurar antes o backup.

**Regra expressa:** o rollback para a baseline (`d5e40da7…`) exige, **antes de reativar o importer legado**, (1) a restauração do backup correspondente (`pre-upgrade`, verificado com `stg_backup_verify`) e (2) a restauração da configuração anterior do Compose (`deploy/staging/compose.easypanel.yml` da baseline, isto é, anterior ao commit `a4db20d`/`4d3dc24`, com imagem `d5e40da7…` e sem escopo). Como o Compose persistente fixa a candidata e `1,2,3`, **variáveis não bastam**: `IBD_IMAGE` pode sobrescrever a imagem, mas `IBD_IMPORT_COMPANIES` está fixo em `1,2,3` no arquivo: reverta o arquivo no repositório (commit de reversão aprovado) ou aponte o Easypanel para o commit/branch anterior, e só então faça o *Deploy*.

Escolha o ponto de retorno:
- **Para a baseline** (`d5e40da7…`): backup `pre-upgrade` (Fase B).
- **Para o estado da Fase C** (candidata, escopo vazio): backup `pre-escopo` (D.0).

```bash
source /root/ibd-stg-lib.sh; stg_discover >/dev/null
# R.1 Easypanel: Stop do serviço. Suspenda produtores sintéticos.
stg_stop
# R.2 (recomendado) preservar o estado com falha para análise:
stg_backup falha-antes-do-rollback
# R.3 validar o backup escolhido e restaurar (volumes, dono, modo e credencial):
BKDIR=$(cat "$BK_ROOT/LAST_pre-upgrade")        # ou LAST_pre-escopo
stg_backup_verify "$BKDIR" && stg_restore "$BKDIR"
```

R.4 Easypanel → configuração (pelo repositório, não por colagem): para a baseline, aponte a fonte para o commit/branch com o Compose anterior; (equivalente histórico por variáveis: `IBD_IMAGE` ainda sobrescreve a imagem, mas **não altera o escopo literal `1,2,3`**, logo é insuficiente) `IBD_IMAGE=ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636` e `IBD_IMPORT_COMPANIES` **vazio**; (para o estado da Fase C: manter o candidato e `IBD_IMPORT_COMPANIES` vazio). **Deploy**, sem remover volumes.

```bash
source /root/ibd-stg-lib.sh
stg_effective "$BASE" ""      # (ou "$CAND" "" ao voltar para a Fase C)
stg_health
python3 "$SRC/scripts/devops/init_staging_a1.py" --image "$BASE" --verify-only   # STAGING_A1_VERIFY=PASS
stg_inventory | diff - /root/ibd-stg-inventario-A.txt   # estado equivalente ao inventário da Fase A
```
Dados recebidos depois do backup foram perdidos no painel e precisam ser republicados pelo produtor sintético. Se o `stg_backup_verify` falhar, **não restaure**: use outro backup ou o volume intacto e acione o responsável.

---

## Resultado da execução (staging, 09/12/2026 — informado pelo operador)

S1–S9: 9/9 PASS · D.6: quatro perfis aprovados; 12 PDFs autorizados corretos e 12 fora do escopo sem vazamento (Poppler 24.02.0) · `D7_FINAL_VALIDATION=PASS`, `A1_STATE_VERIFICATION=PASS`, `STAGING_A1_VERIFY=PASS` · proxy TLS removido; web/receiver saudáveis; rede interna validada; produção saudável.
Persistência: commit implantado `4d3dc248127fe00137fcb909f3e867c8ae33f147`, imagem `sha256:fd2c4a1a…`, escopo `1,2,3`; `SOURCE_COMMIT`, `PERSISTENT_IMAGE`, `PERSISTENT_SCOPE`, `PANEL_PRESERVED`, `EASYPANEL_PERSISTENCE` = PASS; deploy pelo repositório, sem exportação manual (as variáveis anteriores não constavam na interface; não se conclui defeito do Easypanel).
Backups: `20261209T153923Z-pre-upgrade` e `20261209T154956Z-pre-escopo` na VPS e em `C:\Projetos\ibd-staging-backups`; `BACKUP_PRE_ESCOPO=PASS`; `OFFSITE_PRE_ESCOPO=PASS (10/10)`. Restauração **não** exercida na VPS.

## Evidências a devolver
`/root/ibd-stg-inventario-A.txt`; saídas de `stg_backup_verify` (B e D.0); saídas de `stg_effective` (C.2 e D.3); `DEPLOYED_STAGING_HOMOLOGATION=PASS`; JSON de `stg_panel` de S1–S4; custódia de S6/S7; os quatro `RESULTADO` do `stg_web`; `STAGING_A1_VERIFY=PASS`. Não envie `machine.json`, senhas nem o conteúdo dos tar de backup.
