# Staging (`ibd-staging`) — Configuração da VPS e Conectividade

> **Restrição DEVOPS-04:** Estes comandos preparam o ambiente de staging na VPS. **Não** executar em produção, **não** reutilizar volumes/segredos de produção e **não** conceder acesso ao grupo `docker` ao usuário de deployment.

## 1. Operações administrativas manuais na VPS (executar como `root`)

### 1.1 Usuário SSH dedicado (sem root irrestrito e sem socket Docker)
```bash
sudo adduser --disabled-password --gecos "IBD Staging Deploy" ibd-staging-deploy
sudo install -d -m 0700 -o ibd-staging-deploy -g ibd-staging-deploy /home/ibd-staging-deploy/.ssh
# Adicionar chave pública Ed25519 dedicada com restrições SSH:
# no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA... ibd-staging-deploy
sudo install -m 0600 -o ibd-staging-deploy -g ibd-staging-deploy /dev/null /home/ibd-staging-deploy/.ssh/authorized_keys
# Confirmar que ibd-staging-deploy NÃO pertence ao grupo docker:
id ibd-staging-deploy
```

### 1.2 Instalar wrapper restrito e regra sudoers
```bash
sudo install -d -m 0755 -o root -g root /opt/ibd-staging /etc/ibd-staging
# Copiar deploy/i25/compose.json e deploy/staging/* para /opt/ibd-staging (somente leitura para deploy)
sudo install -m 0750 -o root -g root /opt/ibd-staging/deploy/staging/ibd-staging-ctl.sh /usr/local/sbin/ibd-staging-ctl

cat <<'EOF' | sudo tee /etc/sudoers.d/ibd-staging-deploy >/dev/null
Defaults:ibd-staging-deploy !requiretty
ibd-staging-deploy ALL=(root) NOPASSWD: /usr/local/sbin/ibd-staging-ctl validate, \
  /usr/local/sbin/ibd-staging-ctl status, \
  /usr/local/sbin/ibd-staging-ctl health, \
  /usr/local/sbin/ibd-staging-ctl up, \
  /usr/local/sbin/ibd-staging-ctl stop, \
  /usr/local/sbin/ibd-staging-ctl import, \
  /usr/local/sbin/ibd-staging-ctl logs web, \
  /usr/local/sbin/ibd-staging-ctl logs https-receiver, \
  /usr/local/sbin/ibd-staging-ctl pull ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256\:*
EOF
sudo chmod 0440 /etc/sudoers.d/ibd-staging-deploy
sudo visudo -c
```

### 1.3 Autenticação GHCR exclusivamente de leitura (`read:packages`)
Gerar um Fine-grained PAT (ou Classic PAT) no GitHub com permissão mínima **`read:packages` apenas** para o pacote `integracao-bd-dominio`. Na VPS (como `root`, sem gravar no repositório):
```bash
read -rsp "GHCR read-only token: " GHCR_RO_TOKEN && echo
printf '%s\n' "$GHCR_RO_TOKEN" | sudo docker login ghcr.io -u NatanMaia-ops --password-stdin
unset GHCR_RO_TOKEN
```

### 1.4 Segredos e configuração exclusivos de staging
```bash
sudo cp /opt/ibd-staging/deploy/staging/staging.env.example /etc/ibd-staging/staging.env
sudo chmod 0640 /etc/ibd-staging/staging.env
sudo chown root:root /etc/ibd-staging/staging.env
# Editar /etc/ibd-staging/staging.env e definir IBD_TRUSTED_PROXY_IP (IP fixo do proxy na rede ibd-staging-proxy)

# Gerar session_secret exclusivo de staging (UID 10001 = ibd-web):
python3 -c "import secrets; print(secrets.token_urlsafe(48))" | sudo tee /etc/ibd-staging/session_secret >/dev/null
sudo chown root:10001 /etc/ibd-staging/session_secret
sudo chmod 0640 /etc/ibd-staging/session_secret
```

### 1.5 Inicialização inicial de volumes e SQLite de staging
```bash
sudo /usr/local/sbin/ibd-staging-ctl pull ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:6affba0d2970e33e639c2fdcb8dcbf6ab3adbbebabee6e2d43dc65290803166a
sudo /usr/local/sbin/ibd-staging-ctl init-storage
# Provisionar permissões A1 (10001/10002/10003), machine.json (0600 UID 10003),
# IngestionState, incidents e IdentityStore sintéticos nos volumes ibd-staging-* antes do primeiro `up`.
```

## 2. Operações automatizáveis (via SSH restrito / GitHub Actions futuro)
Após a configuração manual acima, o usuário `ibd-staging-deploy` pode executar remotamente apenas os comandos permitidos no wrapper:
```bash
ssh -i <chave_staging> ibd-staging-deploy@<VPS_HOST> "sudo /usr/local/sbin/ibd-staging-ctl pull ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:<DIGEST>"
ssh -i <chave_staging> ibd-staging-deploy@<VPS_HOST> "sudo /usr/local/sbin/ibd-staging-ctl validate"
ssh -i <chave_staging> ibd-staging-deploy@<VPS_HOST> "sudo /usr/local/sbin/ibd-staging-ctl up"
ssh -i <chave_staging> ibd-staging-deploy@<VPS_HOST> "sudo /usr/local/sbin/ibd-staging-ctl health"
ssh -i <chave_staging> ibd-staging-deploy@<VPS_HOST> "sudo /usr/local/sbin/ibd-staging-ctl stop"
```
