# ME-06.4 — Runbook de implantação em produção (Linux primeiro, Windows depois)

Executor: operador. Nada aqui foi executado. Reutiliza o padrão validado da ME-05 (`me05-runbook-staging-easypanel.md`): backup por volume com dono/modo numéricos, `SHA256SUMS`, restauração verificada, imagem por digest. Nenhum segredo é impresso.

Convenções: `P` = projeto Compose de produção, `SRC` = código do commit candidato extraído em diretório novo (não executar nada de dentro do diretório baixado além dos scripts citados), `CAND` = digest da imagem candidata (staging homologou `…@sha256:fd2c4a1a…0c70c`; **confirmar** que é a imagem a implantar).

## P0 — Inventário somente leitura (autônomo; não depende de nenhuma biblioteca na VPS)

Cole o bloco inteiro no terminal da VPS como `root`. Nada é alterado: só `docker ps/inspect/image inspect`, `docker compose config` (não sobe nada), leitura de arquivos e de crontab. Valores de variáveis são mascarados (só nomes; exceto `IBD_IMAGE`, `IBD_ALLOW_SNAPSHOT_V3` e a *contagem* de empresas). Salve em arquivo e envie: `... 2>&1 | tee /root/ibd-p0-$(date +%Y%m%d).txt`.

```bash
set +e
echo "== host: $(hostname) $(date -u +%FT%TZ)"; docker --version; docker compose version
echo "== projetos Compose com servico web e https-receiver"
docker ps -a --format '{{.Label "com.docker.compose.project"}}' | sort | uniq -c | sort -rn
for p in $(docker ps -a --format '{{.Label "com.docker.compose.project"}}' | sort -u); do
  [ -n "$(docker ps -aq --filter label=com.docker.compose.project=$p --filter label=com.docker.compose.service=https-receiver)" ] && echo "CANDIDATO: $p"; done
# Defina P com o projeto correto ANTES de rodar o restante, se houver mais de um candidato:
P="${P:-$(for p in $(docker ps -a --format '{{.Label "com.docker.compose.project"}}' | sort -u); do [ -n "$(docker ps -aq --filter label=com.docker.compose.project=$p --filter label=com.docker.compose.service=https-receiver)" ] && echo $p; done | head -1)}"
echo "P=$P"; [ -n "$P" ] || { echo "ERRO: projeto nao identificado"; }

echo; echo "== containers do projeto (inclui parados e o importer avulso): servico | nome | estado | imagem referenciada | ID da imagem | digest | criada"
for c in $(docker ps -aq --filter label=com.docker.compose.project=$P); do
  img=$(docker inspect -f '{{.Config.Image}}' $c); id=$(docker inspect -f '{{.Image}}' $c)
  echo "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}} | {{.Name}} | {{.State.Status}} (health={{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}) | ' $c)$img | $id | $(docker image inspect -f '{{join .RepoDigests ","}} | {{.Created}}' "$id" 2>/dev/null)"
done | sort

echo; echo "== servicos por imagem EFETIVA (web, https-receiver, importer): o que o Compose atual resolveria e o que esta rodando"
WEBC=$(docker ps -aq --filter label=com.docker.compose.project=$P --filter label=com.docker.compose.service=web | head -1)
WD=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' $WEBC)
CF=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' $WEBC)
ENVF=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.environment_file"}}' $WEBC)
echo "WD=$WD"; echo "CF=$CF"; echo "ENVF=${ENVF:-<ausente>}"
CFARGS=""; for f in ${CF//,/ }; do CFARGS="$CFARGS -f $f"; done; [ -n "$ENVF" ] && CFARGS="$CFARGS --env-file $ENVF"
docker compose -p "$P" --project-directory "$WD" $CFARGS --profile importer --profile maintenance config --format json 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
for n, s in sorted(d.get("services", {}).items()):
    e = s.get("environment") or {}
    comp = e.get("IBD_IMPORT_COMPANIES")
    print("compose resolve: %-22s imagem=%s perfis=%s IBD_IMPORT_COMPANIES=%s IBD_ALLOW_SNAPSHOT_V3=%s" % (n, s.get("image"), s.get("profiles", "-"), ("(%d codigos)" % len([x for x in comp.split(",") if x])) if comp else ("vazio" if "IBD_IMPORT_COMPANIES" in e else "AUSENTE"), e.get("IBD_ALLOW_SNAPSHOT_V3", "-")))
' || echo "AVISO: compose config falhou (env-file/arquivos nao localizados?)"
echo "-- Compose atual contem IBD_IMPORT_COMPANIES? (0 = compose anterior a ME-05)"; grep -c IBD_IMPORT_COMPANIES ${CF//,/ }
echo "-- env-file (somente nomes; valores mascarados)"; [ -f "$ENVF" ] && sed -E 's/^(IBD_IMAGE|IBD_ALLOW_SNAPSHOT_V3|IBD_PROXY_NETWORK)=(.*)/\1=\2/; t; s/^([A-Za-z0-9_]+)=.*/\1=***/' "$ENVF"
echo "-- ultima execucao do importer (execucoes avulsas ficam como containers parados)"
docker ps -a --filter label=com.docker.compose.project=$P --filter label=com.docker.compose.service=importer --format '{{.Names}} {{.Image}} {{.Status}} criado={{.CreatedAt}}'

echo; echo "== revisao do CODIGO dentro de cada imagem distinta (container descartavel, sem rede, sem volumes, sem alterar nada)"
echo "referencia (sha256[:12] do arquivo): snapshots.py 0a2bef6b26e9=ate 5ccb283 | cb1b215856f0=candidata a4db20d ; web.py 525ccad0b111=fa97eb8, d004d748db0d=5edab16/5ccb283, 7bdfaf263f83=candidata ; sync.py d52c34fd0413=ate 5ccb283, 96dc84cecbdf=candidata"
for img in $(docker ps -a --filter label=com.docker.compose.project=$P --format '{{.Image}}' | sort -u); do
  echo "-- $img"
  docker run --rm --pull=never --network none --read-only --entrypoint python "$img" -c '
import hashlib, importlib, pathlib
for m in ("snapshots","web","sync","vacations","https_receiver"):
    f = pathlib.Path(importlib.import_module("integracao_bd_dominio." + m).__file__)
    print("  %-15s %s" % (m + ".py", hashlib.sha256(f.read_bytes()).hexdigest()[:12]))
import integracao_bd_dominio.snapshots as s; print("  import_company_snapshot:", hasattr(s, "import_company_snapshot"))' 2>&1 | head -8
done

echo; echo "== agendador do importer (cron/systemd/Easypanel)"
crontab -l 2>/dev/null | grep -v '^#' | grep -i -E 'ibd|importer|compose' ; ls /etc/cron.d 2>/dev/null; grep -rl -i -E 'ibd|importer' /etc/cron* /var/spool/cron 2>/dev/null
systemctl list-timers --all --no-pager 2>/dev/null | grep -i -E 'ibd|importer'; systemctl list-units --no-pager 2>/dev/null | grep -i -E 'ibd|importer'

echo; echo "== volumes e rede"
for c in $(docker ps -aq --filter label=com.docker.compose.project=$P); do docker inspect -f '{{range .Mounts}}{{.Type}} {{.Name}} -> {{.Destination}} rw={{.RW}}{{"\n"}}{{end}}' $c; done | sort -u
docker network ls --format '{{.Name}} internal={{.Internal}}' | grep -i -E 'ibd|proxy'; for n in $(docker network ls -q); do docker network inspect -f '{{.Name}} internal={{.Internal}}' $n; done 2>/dev/null | grep -i ibd

echo; echo "== credencial do remetente (nao secreta) e usuarios x empresas (somente leitura, imagem em execucao do web)"
BASE=$(docker inspect -f '{{.Config.Image}}' $WEBC)
MSV=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/run/secrets"}}{{.Name}}{{end}}{{end}}' $(docker ps -aq --filter label=com.docker.compose.project=$P --filter label=com.docker.compose.service=https-receiver | head -1))
IDV=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/identity"}}{{.Name}}{{end}}{{end}}' $WEBC)
PNV=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/panel"}}{{.Name}}{{end}}{{end}}' $WEBC)
docker run --rm --pull=never --network none --user 0:0 --read-only -v "$MSV":/m:ro --entrypoint python "$BASE" -c "import json;m=json.load(open('/m/machine.json'));print('sender',m['sender'],'key_id',m['key_id'],'empresas(%d)'%len(m['companies']),sorted(m['companies']))"
docker run --rm --pull=never --network none --user 0:0 --read-only -v "$IDV":/identity:ro --entrypoint python "$BASE" -c "
import sqlite3
c = sqlite3.connect('file:/identity/identity.sqlite3?mode=ro&immutable=1', uri=True)
for r in c.execute('select u.login, u.administrator, u.active, coalesce((select group_concat(company_id) from user_company_permissions where user_id=u.id),\"-\"), coalesce((select group_concat(module) from user_module_permissions where user_id=u.id),\"-\") from users u order by u.login'):
    print('login=%s admin=%s ativo=%s empresas=%s modulos=%s' % r)" | tee /root/ibd-prod-usuarios-antes.txt
echo "== painel atual (contagens por empresa; sem nomes de pessoas)"
docker run --rm --pull=never --network none --user 10001:10001 --read-only -v "$PNV":/panel:ro --entrypoint python "$BASE" -c "
import collections
from integracao_bd_dominio import snapshots
d = snapshots.load_snapshot('/panel/painel.sqlite3', allow_v3=True)
print('snapshot_id', d['snapshot_id'], 'empresas', len(d['companies']), 'funcionarios', len(d['employees']), 'ferias', len(d['vacations']), 'asos', len(d.get('certificates', d.get('asos', []))), 'company_state', len(d.get('company_state', [])))
for k, v in sorted(collections.Counter(e['codi_emp'] for e in d['employees']).items()): print('  empresa', k, 'funcionarios', v)"
echo "== FIM P0 (nada foi alterado)"
```

**Interpretação (não aja ainda; envie a saída):** o web, o receiver e o importer podem estar em imagens diferentes — a tabela "containers do projeto" e a linha "compose resolve" mostram a imagem de cada serviço; os hashes por imagem identificam a release (`snapshots.py` `0a2bef6b26e9` = ≤`5ccb283`, sem `import_company_snapshot` por empresa → importer legado; `cb1b21585…` = candidata). Se a imagem do importer for legada, **não execute o importer até P3**, e o escopo da credencial será substituído em P3.

## P1 — Janela e parada

Crie a biblioteca de apoio (ainda não existe na VPS; leitura/ações explícitas só nas funções chamadas depois):

```bash
cat > /root/ibd-prod-lib.sh <<'LIB'
export P="${P:?defina P (projeto Compose de producao, ex.: ibd-prod)}"
export CAND="${CAND:?defina CAND (imagem candidata por digest)}"
export BK_ROOT=/root/ibd-prod-backups
export WORK=/root/ibd-prod-work
R0="docker run --rm --pull=never --network none --user 0:0"
unset IBD_IMAGE IBD_IMPORT_COMPANIES
pdc_cid() { docker ps -aq --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=$1" | head -1; }
pdc_discover() {   # arquivos reais do Compose, env-file e volumes (por montagem real dos containers)
  local cid f; cid=$(pdc_cid web); [ -n "$cid" ] || { echo "ERRO: web de $P nao encontrado"; return 1; }
  WD=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$cid")
  CF=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$cid")
  ENVF=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.environment_file"}}' "$cid")
  CFARGS=""; for f in ${CF//,/ }; do CFARGS="$CFARGS -f $f"; done
  [ -n "$ENVF" ] && CFARGS="$CFARGS --env-file $ENVF"
  VOLS=$(docker ps -aq --filter "label=com.docker.compose.project=$P" | xargs -r docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{"\n"}}{{end}}{{end}}' | sort -u | tr '\n' ' ')
  export WD CF ENVF CFARGS VOLS; echo "WD=$WD"; echo "CF=$CF"; echo "ENVF=${ENVF:-<ausente: informe com --env-file>}"; echo "VOLUMES=$VOLS"
}
pdc() { docker compose -p "$P" --project-directory "$WD" $CFARGS "$@"; }
pdc_writers() { local v; for v in $VOLS; do docker ps --filter "volume=$v" --format '{{.Names}} ({{.Image}})'; done | sort -u; }
pdc_stop() { docker ps -q --filter "label=com.docker.compose.project=$P" | xargs -r docker stop -t 30
  [ -z "$(pdc_writers)" ] && echo "OK: nenhum escritor" || { echo "ERRO: escritores ativos:"; pdc_writers; return 1; }; }
pdc_health() { local svc cid st ports
  for svc in https-receiver web; do cid=$(docker ps -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=$svc" | head -1)
    [ -n "$cid" ] || { echo "ERRO: $svc parado"; return 1; }
    st=$(docker inspect -f '{{.State.Health.Status}}' "$cid"); ports=$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$cid")
    echo "$svc health=$st ports=$ports image=$(docker inspect -f '{{.Config.Image}}' "$cid")"
    [ "$st" = healthy ] || { echo "FALHA: $svc"; return 1; }; done; }
pdc_backup() {   # $1 rotulo; servicos parados; imagem usada = imagem em execucao antes (BASE) para tar/find
  local label="$1" dir v; [ -z "$(pdc_writers)" ] || { echo "ERRO: escritores ativos"; return 1; }
  dir="$BK_ROOT/$(date -u +%Y%m%dT%H%M%SZ)-$label"; install -d -m 0700 "$BK_ROOT" "$dir"
  docker ps -a --filter "label=com.docker.compose.project=$P" --format '{{.Names}} {{.Image}} {{.Status}}' > "$dir/containers.txt"
  for f in ${CF//,/ } ${ENVF}; do [ -f "$f" ] && cp -p "$f" "$dir/cfg-$(basename "$f")"; done
  for v in $VOLS; do $R0 --read-only -v "$v":/v:ro -v "$dir":/out "$BASE" sh -c \
    "umask 077; tar --numeric-owner --acls --xattrs -C /v -cpf /out/$v.tar . && find /v -printf '%U:%G %m %y %P\n' | LC_ALL=C sort > /out/$v.find" || { echo "ERRO: backup $v"; return 1; }; done
  ( cd "$dir" && sha256sum ./* > SHA256SUMS.tmp && mv SHA256SUMS.tmp SHA256SUMS && chmod 0600 ./* ); echo "$dir" > "$BK_ROOT/LAST_$label"; echo "BACKUP_DIR=$dir"
}
pdc_backup_verify() { local dir="$1" x v; ( cd "$dir" && sha256sum -c SHA256SUMS ) || return 1
  x=$(mktemp -d /root/ibd-prod-verify.XXXXXX); chmod 0700 "$x"
  for v in $VOLS; do mkdir "$x/$v"; tar --numeric-owner -xpf "$dir/$v.tar" -C "$x/$v" || { rm -rf "$x"; return 1; }
    diff <(find "$x/$v" -printf '%U:%G %m %y %P\n' | LC_ALL=C sort) "$dir/$v.find" >/dev/null && echo "OK $v" || { echo "FALHA $v: dono/modo"; rm -rf "$x"; return 1; }; done
  $R0 -v "$x":/x:ro "$BASE" python -c "
import glob, sqlite3
for pat in ('*panel*/*.sqlite3','*identity/*.sqlite3','*ingestion/*.sqlite3'):
    for f in glob.glob('/x/'+pat):
        r = sqlite3.connect('file:%s?mode=ro&immutable=1' % f, uri=True).execute('PRAGMA quick_check').fetchone()[0]; print('quick_check', f.split('/x/')[1], r); assert r == 'ok'
" || { rm -rf "$x"; return 1; }
  rm -rf "$x"; echo "BACKUP_VERIFICADO=PASS ($dir)"; }
pdc_restore() { local dir="$1" v; [ -z "$(pdc_writers)" ] || { echo "ERRO: escritores ativos"; return 1; }; ( cd "$dir" && sha256sum -c SHA256SUMS ) || return 1
  for v in $VOLS; do $R0 -v "$v":/v -v "$dir":/in:ro "$BASE" sh -c \
    "find /v -mindepth 1 -delete && tar --numeric-owner --acls --xattrs -xpf /in/$v.tar -C /v && find /v -printf '%U:%G %m %y %P\n' | LC_ALL=C sort > /tmp/now && diff /tmp/now /in/$v.find" && echo "OK restaurado $v" || { echo "ERRO $v"; return 1; }; done; echo "RESTAURACAO=PASS"; }
LIB
bash -n /root/ibd-prod-lib.sh && echo "sintaxe ok"
```

Depois: `export P=<projeto> CAND=<imagem-candidata@sha256:...>; source /root/ibd-prod-lib.sh; pdc_discover`.

No RA-SERVIDOR (operador): confirmar que a tarefa não está em execução (`1-preparar.ps1` recusa se estiver). Se desejar impedir uma execução durante a janela: `Disable-ScheduledTask -TaskName IBD-Sincronizacao-Operacional` (reabilitada no P4; o script `2-ativar.ps1` não reabilita).
No Linux: desligar o agendador do importer (se houver) e parar:
```bash
source /root/ibd-prod-lib.sh; pdc_discover; pdc_stop
```

## P2 — Backup coordenado, verificação e cópia externa protegida

```bash
source /root/ibd-prod-lib.sh; pdc_discover
export BASE=$(docker inspect -f '{{.Config.Image}}' "$(docker ps -aq --filter "label=com.docker.compose.project=$P" | head -1)")
pdc_backup pre-me06                       # todos os volumes (inclui machine-secret) + compose/env + dono/modo/ACL
BK=$(cat "$BK_ROOT/LAST_pre-me06"); pdc_backup_verify "$BK"      # BACKUP_VERIFICADO=PASS
```
Cópia externa protegida (cifrada; a frase fica em arquivo 0600 fora do backup, **nunca** em argumento de comando; guarde-a separadamente do destino):
```bash
umask 077
[ -f /root/.ibd-bk-pass ] || { head -c 48 /dev/urandom | base64 > /root/.ibd-bk-pass; }       # anote a frase em cofre; sem ela o backup nao abre
OUT=/root/$(basename "$BK").tar.enc
tar -C "$BK_ROOT" -cf - "$(basename "$BK")" | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass file:/root/.ibd-bk-pass -out "$OUT"
sha256sum "$OUT" | tee "$OUT.sha256"
# teste de abertura (lista, sem extrair):
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass file:/root/.ibd-bk-pass -in "$OUT" | tar -tf - | head -5
# envio (destino fora desta VPS; ajuste usuario@host:/dir):
scp -p "$OUT" "$OUT.sha256" <usuario@destino-externo>:<diretorio-protegido>/
ssh <usuario@destino-externo> "cd <diretorio-protegido> && sha256sum -c $(basename "$OUT").sha256"
```
Critério: `BACKUP_VERIFICADO=PASS`, teste de abertura ok e hash conferido no destino. **Sem isso, não prosseguir.**

## P3 — Atualização do Linux (somente com P2 aprovado)

3.1 Credencial (serviços parados; preserva dono 10003 e modo 0600; não imprime segredos). Defina a lista de 131 códigos (de `C:\Projetos\ibd-windows-me06\empresas.csv`):
```bash
export CODES='<cole-aqui-os-131-codigos-separados-por-virgula>'
MS=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/run/secrets"}}{{.Name}}{{end}}{{end}}' "$(pdc_cid https-receiver)")
docker run --rm --pull=never --network none --user 10003:10003 -e CODES -v "$MS":/m "$CAND" python -c "
import json, os, tempfile
p='/m/machine.json'; m=json.load(open(p)); old=sorted(m['companies'])
new=sorted({int(x) for x in os.environ['CODES'].split(',')}); assert len(new)==131 and set(old)<=set(new), (len(new), 'credencial atual nao e subconjunto')
m['companies']=new; fd,t=tempfile.mkstemp(dir='/m'); os.fchmod(fd,0o600)
with os.fdopen(fd,'w') as f: json.dump(m,f)
os.replace(t,p); print('empresas na credencial:', len(old), '->', len(new))"
```
3.2 Compose e ambiente (guarde cópias; `pdc_backup` já copiou os originais):
```bash
cp -p "${CF%%,*}" "${CF%%,*}.pre-me06"; cp -p "$ENVF" "$ENVF.pre-me06"
# Compose: substituir pelo do commit candidato (extraido em $SRC), apos conferir o diff:
diff "${CF%%,*}" "$SRC/deploy/i25/compose.json"                  # revisar: deve diferir so por IBD_IMPORT_COMPANIES / ajustes homologados
cp "$SRC/deploy/i25/compose.json" "${CF%%,*}"
# Ambiente: IBD_IMAGE=$CAND e IBD_IMPORT_COMPANIES=<131 codigos>; manter IBD_ALLOW_SNAPSHOT_V3=yes (ja existente)
sed -i -e "s|^IBD_IMAGE=.*|IBD_IMAGE=$CAND|" "$ENVF"
grep -q '^IBD_IMPORT_COMPANIES=' "$ENVF" && sed -i -e "s|^IBD_IMPORT_COMPANIES=.*|IBD_IMPORT_COMPANIES=$CODES|" "$ENVF" || echo "IBD_IMPORT_COMPANIES=$CODES" >> "$ENVF"
grep -E '^(IBD_IMAGE|IBD_ALLOW_SNAPSHOT_V3)=' "$ENVF"            # (nao imprimir demais; a lista de empresas ja foi definida acima)
```
3.3 Prova do efetivo e subida (receiver e web apenas; **o importer não é executado aqui**):
```bash
pdc --profile importer config --images | sort -u                  # deve ser exatamente $CAND
pdc --profile importer run --rm --no-deps --entrypoint env importer | grep -c "^IBD_IMPORT_COMPANIES=$CODES\$"   # 1
pdc up -d https-receiver web; sleep 20; pdc_health
```
Se o agendador do importer existir, ele passa a usar o Compose/env atualizados; mantenha-o desligado até o P5.

## P4 — Windows (RA-SERVIDOR), apenas com o Linux saudável

No `C:\Projetos\ibd-windows-me06` copiado ao servidor (PowerShell 5.1 como Administrador):
```powershell
Set-Location <pasta-do-pacote>
.\1-preparar.ps1                                   # manifesto, 131 codigos, backup da configuracao, release-70436b6, validacao da credencial
.\2-ativar.ps1 -Backup <backup-me06-AAAAMMDDTHHMMSS>            # simulacao
.\2-ativar.ps1 -Backup <backup-me06-AAAAMMDDTHHMMSS> -Confirmar -IniciarAgora
Enable-ScheduledTask -TaskName IBD-Sincronizacao-Operacional   # somente se foi desabilitada no P1
```
Resultado da primeira execução: `LastTaskResult` 0 = completa; **3 = parcial (EXIT 3) e NÃO é aprovação da implantação**: identifique as empresas omitidas (log sem dados pessoais), resolva e repita antes de seguir para P5. Nada de `--empresas` em andamento → **não** execute o importer antes de o recebimento ser confirmado:
```bash
source /root/ibd-prod-lib.sh; pdc_discover
docker logs --since 15m "$(pdc_cid https-receiver)" 2>&1 | grep -c -i -E 'accepted|aceit'    # >= 1 (ajuste ao texto de log observado)
docker run --rm --pull=never --network none --user 0:0 -v "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/inbox"}}{{.Name}}{{end}}{{end}}' "$(pdc_cid https-receiver)")":/i:ro "$CAND" sh -c 'ls -l /i | head'
```

## P5 — Primeira importação, escopo administrativo, permissões e reconciliação

5.1 Importer uma vez (consome o inbox para o painel; o painel recebe as 131 empresas):
```bash
source /root/ibd-prod-lib.sh; pdc_discover; pdc --profile importer run --rm --no-deps importer; echo "importer exit=$?"
```
5.2 Escopo administrativo (empresas só existem no painel após 5.1). Reutiliza `i263_provision_admin_scope.py`; `<prefixo>` é o prefixo operacional (`ibd-prod-`), `<login>` o administrador, e os 131 códigos entram como `--company` repetido. Primeiro sem `--apply`:
```bash
cd "$SRC"; ARGS=""; for c in ${CODES//,/ }; do ARGS="$ARGS --company $c"; done
IMGID=$(docker image inspect "$CAND" -f '{{.Id}}')
python3 scripts/i263_provision_admin_scope.py --operational-prefix <prefixo> --authorized-operational-prefix <prefixo> --login <login> $ARGS --module vacations --module asos --image "$CAND" --image-id "$IMGID"
# revisar o preflight; entao repetir acrescentando:  --apply --confirm-scope-provisioning
```
5.3 Permissões dos usuários (comparar com `/root/ibd-prod-usuarios-antes.txt`): repetir a consulta de identidade do P0 em `/root/ibd-prod-usuarios-depois.txt` e `diff`. Esperado: nenhum usuário não administrador ganhou empresas; só `<login>` ganhou as 131. Na interface, com o navegador: (a) administrador vê 131 empresas; (b) um usuário restrito vê somente as suas; (c) um usuário sem empresas não vê nenhuma; (d) tentar `?company=<empresa alheia>` não lista dados dela.
5.4 Reconciliação de contagens. **Referência = a primeira extração operacional** (o log/saída do primeiro `LastTaskResult` 0, com contagens por empresa publicadas por empresa — anote-as); os números da ME-06.3 (131 empresas, 286 funcionários, 612 férias, 408 ASOs) são só referência histórica. Compare com o painel após o P5.1 (o bloco "painel atual" do P0, reexecutado) e, se a diferença for relevante, repita `ibd_medicao_empresas.py` no RA-SERVIDOR logo depois. Esperado: `empresas`=131 e `company_state`=131, totais iguais aos da primeira extração; diferenças só por movimento no Domínio entre extração e consulta; `0 omitidas`.
5.5 Religar o agendador do importer (se existia) e acompanhar a execução horária seguinte (3 ciclos).

## Rollback

Princípio da ME-05: **nunca** reativar o importer legado sobre painel multiempresa sem restaurar o backup.
- **Windows:** `.\3-reverter.ps1 -Backup <backup-me06-…> -Confirmar` (restaura a ação anterior: release `5edab16`, sem `--empresas`). A credencial nunca é alterada pelo pacote.
- **Linux:** parar (`pdc_stop`), restaurar `pdc_restore "$BK"` (a imagem do container `restore` é `BASE`), restaurar `${CF%%,*}.pre-me06` e `$ENVF.pre-me06` sobre os arquivos atuais, `pdc up -d https-receiver web`, `pdc_health`. Isso também restaura `machine.json` (volume machine-secret) com as empresas anteriores.
- Cópia externa: decifrar com `openssl enc -d … -pass file:/root/.ibd-bk-pass -in <arquivo>.tar.enc | tar -xf - -C <destino>` e validar `SHA256SUMS` antes de qualquer restauração.
