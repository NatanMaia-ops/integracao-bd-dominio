# `docker/` — Artefatos Históricos de Laboratório (Não Operacionais)

> **Status:** **HISTÓRICO / SUPERADO** — preservado exclusivamente para rastreabilidade das fases anteriores de homologação e dos testes de regressão associados. **Não utilizar em produção nem como baseline operacional da arquitetura A1.**

## Relação com a arquitetura vigente

- A direção arquitetural aprovada para o MVP é a **Alternativa A1** (extração controlada no Windows autorizado → snapshot JSON v3 → transporte HTTPS autenticado sobre WireGuard → receptor Linux), conforme `docs/projeto/DECISOES.md` (`D216-01`).
- Os manifestos operacionais atuais do receptor HTTPS encontram-se em `deploy/i25/`.

## Subdiretórios preservados

| Diretório | Papel histórico | Situação atual |
|---|---|---|
| `docker/mvp05b14-sftp/` | Laboratório SFTP isolado (MVP-05B.14) | Superado pelo transporte HTTPS autenticado |
| `docker/mvp05b15-integrated/` | Laboratório integrado SFTP + importador (MVP-05B.15) | Superado por `deploy/i25/` |
| `docker/i231-receiver/` | Imagem intermediária do receptor (I23.1) | Superado por `deploy/i25/Dockerfile` |
