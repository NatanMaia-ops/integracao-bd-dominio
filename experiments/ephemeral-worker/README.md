# `experiments/ephemeral-worker/` — Laboratório Histórico (`D2.3`–`D2.15-I`)

> **Status:** **LABORATÓRIO HISTÓRICO / NÃO OPERACIONAL** — preservado para rastreabilidade das investigações `D2.3` a `D2.15-I` sobre worker efêmero isolado e análise estrutural ZIP/ZIP64 sem extração de backups `.dom`.

## Contexto arquitetural

- Após o estudo documental `D2.16-A` e a decisão `D216-01` em `docs/projeto/DECISOES.md`, o MVP segue pela **Alternativa A1** (extração controlada no Windows autorizado → snapshot JSON v3 → receptor HTTPS Linux).
- A Alternativa A3 (execução de servidor SAP SQL Anywhere em worker Linux) encontra-se **suspensa**.
- Os scripts, testes sintéticos e evidências JSON contidos neste diretório (`evidence/D2.4-docker-result.json`, `evidence/D2.5-image-result.json`) referem-se exclusivamente a ensaios sintéticos locais e **não** fazem parte da cadeia operacional do MVP.
