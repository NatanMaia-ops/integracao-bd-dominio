#!/bin/sh
# Somente leitura; execução na VPS exige autorização posterior.
set -eu
printf '%s\n' 'Sistema e arquitetura:'
uname -srm
printf '%s\n' 'Recursos:'
getconf _NPROCESSORS_ONLN
df -h "${1:-/}"
if [ -r /proc/meminfo ]; then sed -n '1,3p' /proc/meminfo; fi
printf '%s\n' 'Ferramentas instaladas:'
command -v docker || true
command -v nginx || true
command -v caddy || true
printf '%s\n' 'Identidade atual:'
id
printf '%s\n' 'Listeners:'
if command -v ss >/dev/null 2>&1; then ss -lnt; fi
