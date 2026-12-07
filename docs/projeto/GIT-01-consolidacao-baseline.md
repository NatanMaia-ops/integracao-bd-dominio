# GIT-01 — Consolidação Versionada da Baseline Oficial (`82b0d45`)

**Estado:** **ENCERRADA FORMALMENTE** em 07/12/2026.  
**Referência oficial de desenvolvimento do projeto IBD:** commit `82b0d45` (`82b0d4563a64f75e5a630bbc45126e6fa97b56ca`), branch `fix/aud09-sap-odbc-attribute`, construído sobre `cd04837`.  
**Estado operacional da arquitetura A1:** **NO-GO operacional mantido** (nenhum acesso a `RA-SERVIDOR`, VPS, SQL Anywhere real, backups reais, credenciais de produção, rede, firewall, WireGuard ou Traefik).

---

## 1. Commits Consolidados (439 arquivos sobre `cd04837`)

| Ordem | Hash curto | Hash completo | Arquivos | Mensagem |
|---:|---|---|---:|---|
| C1 | `afe9664` | `afe96643495685b6bc8ce8c1f138ec4aa248d664` | 4 | `chore: harden repository hygiene` |
| C2 | `e11854f` | `e11854f6681e5a72ab9ec42c20469c8416392243` | 81 | `feat: consolidate MVP v3 application baseline` |
| C3 | `7cea6d6` | `7cea6d699432dbe8572e3b72dafcd94c27494d61` | 232 | `feat: consolidate A1 operational baseline` |
| C4 | `82b0d45` | `82b0d4563a64f75e5a630bbc45126e6fa97b56ca` | 122 | `docs: consolidate project history and laboratory references` |
| **Total** | — | — | **439** | Zero duplicatas, zero órfãos, zero segredos/PII/artefatos indevidos |

- **Bloqueadores resolvidos em `GIT-01B`:**
  - `GIT-BLQ-01`: substituição de fixtures `.pem` locais por geração efêmera de certificados TLS sintéticos em tempo de teste (`tests/tls_ephemeral_fixture.py`), preservando CA explícita e rejeição de hostname divergente (`127.0.0.1`).
  - `GIT-BLQ-02`: declaração de `cryptography>=50.0.1` no grupo `dev` de `pyproject.toml` e atualização cirúrgica de `uv.lock` (`cryptography v51.0.1`).
  - `GIT-BLQ-03`: varredura de segurança nos 439 arquivos (zero chaves privadas reais, zero licenças SAP, zero CPFs/CNPJs, zero binários indevidos).
  - `GIT-BLQ-04`: distinção auditada entre as 143 suítes sintéticas `tests/test_*.py` (100% independentes de `artifacts/`) e os 2 helpers interativos `I25.5C2` (`i255c2_fault_env.py`, `i255c2_negative_compose.py`).
  - `GIT-BLQ-05`: preservação seletiva e recuperação integral verificadas.
- **Integridade do supervisor `D2.16-D` (`scripts/supervise_sqlanywhere17_metadata.py`):** SHA-256 `9613c20dcf677591d58f3855724cedb25ccb9a6d00096b5deee9e2feca7a0daa` preservado no workspace original e no blob Git versionado (`git show 82b0d45:scripts/supervise_sqlanywhere17_metadata.py`).

---

## 2. Preservação Externa e Recuperação Integral

- **Backup principal (pré-GIT-01B):** `C:\Users\natan\AppData\Local\Backup\ibd-git01b-20261207`
  - `repo-cd04837.bundle` (`git bundle verify` aprovado; SHA-256 `7c868daa1b8c0ca134b83165760b3f37146a3837a094c39046cd41bdf0971b54`).
  - `tracked-43-files.patch` (patch binário verificado sem segredos; SHA-256 `2171ce5660f8810727c63b9b3162c41e5c5d0749ff36c51cbeccc2bead36699d`).
  - `untracked-allowlist/` (**392** arquivos essenciais) e `historical-evidence/` (**804** arquivos históricos sem segredos/ACLs), com `SHA256SUMS.txt` (**1.199** entradas; SHA-256 `6636ec46c69fe29984772e731b6e821100198a9496d098df9a82dd88a096313e`).
  - **Recuperação integral comprovada em ambiente isolado:** clone do bundle → `git checkout cd04837` → `git apply tracked-43-files.patch` (`43` arquivos aplicados) + restauração dos `392` arquivos não rastreados essenciais com 100% dos hashes conferidos (`FULL_RECOVERY_VERIFY=PASS`).
- **Complemento seletivo GIT-01B:** `C:\Users\natan\AppData\Local\Backup\ibd-git01b-delta-20261207` (**13** arquivos preservados sem sobrescrever o backup original; manifesto `SHA256SUMS.txt` SHA-256 `6cd5173a7ec97125b2c96b017f4cf9990be14ef25909e6c1532091dc3de164dc`).

---

## 3. Validação em Checkout Limpo Isolado

Executada em clone isolado de `82b0d45`, sem `.venv` reaproveitado, sem `artifacts/`, sem `tests/fixtures/*.pem` e sem arquivos não rastreados:

- **Instalação reproduzível:** `uv sync --frozen` (`exit 0`, incl. `cryptography==51.0.1`) e `uv lock --check` (`exit 0`).
- **Integridade estática e documental:** `327/327` arquivos `.py` compilados; todos os imports de `src/integracao_bd_dominio/` aprovados; `263` links Markdown relativos em `docs/` verificados com `0` quebrados.
- **Regressão consolidada offline/sintética:**
  - `tests/`: `3.089` coletados → **`2.986` aprovados** (+ `51` subtests), **`103` ignorados**, **`0` falhas** (`153,22 s`).
  - `experiments/ephemeral-worker/` (14 módulos offline/sintéticos): `97` coletados → **`76` aprovados** (+ `23` subtests), **`21` ignorados**, **`0` falhas** (`11,29 s`).
  - **Total consolidado:** **`3.186` coletados, `3.062` aprovados (+ `74` subtests), `124` ignorados, `0` falhas**.
  - **Não executados (classificados separadamente):** 3 suítes de container Docker (`test_consumer_container.py`, `test_image_runtime.py`, `test_output_handoff.py`), 2 scripts PowerShell legados de layout Docker e helpers interativos não-`test_*.py`.

---

## 4. Riscos Residuais Registrados

1. **Normalização LF/CRLF no Windows (`core.autocrlf=true`):** o blob Git de `scripts/supervise_sqlanywhere17_metadata.py` preserva o SHA-256 exato em LF (`9613c20d...`), mas um clone Windows com `core.autocrlf=true` grava CRLF em disco (`d6136eab...`).
2. **Cobertura Linux/POSIX não exercitada no Windows:** 124 testes (permissões POSIX, UID/GID, volumes Linux, `flock`, `chown` em root Docker, symlinks sem privilégio e 4 casos Host-Only congelados) foram ignorados nesta estação Windows.
3. **Cobertura Docker runtime não executada nesta etapa:** as 3 suítes de container do laboratório histórico e ensaios interativos Docker não foram executados.
4. **Resíduos locais fora do Git (não removidos):** cópia pré-incorporação `i2634_c2_mtls.py` na raiz, `artifacts/`, `sadiags.xml`, wheelhouses locais e os 20 diretórios com ACL restrita permanecem intocados em disco e excluídos do versionamento.

---

## 5. Pendências Futuras (Não Implementadas Nesta Etapa)

1. Definir a política de normalização LF/CRLF (ex.: `.gitattributes` e regra de hashing de artefatos) **antes da distribuição Windows em `F4`**.
2. Validar os testes Linux/POSIX relevantes para o receptor HTTPS em laboratório Linux isolado.
3. Implementar o lock de execução simultânea do extrator/supervisor **antes de qualquer agendamento automático**.
4. Resolver os bloqueadores operacionais **`BLQ-01` a `BLQ-09`** conforme suas dependências reais na sequência `F0`–`F7` ([D2.16-C](incrementos/D2.16-C-preparacao-homologacao-a1.md) e [D2.16-F0](incrementos/D2.16-F0-preparacao-documental.md)).

---

## 6. Encaminhamento

- **`GIT-01` formalmente encerrada.**
- **Retorno ao roadmap operacional:** próxima fase preparada documentalmente é **`F0`** ([D2.16-F0-preparacao-documental.md](incrementos/D2.16-F0-preparacao-documental.md)), aguardando autorização explícita do operador e do responsável pela infraestrutura.
- **Arquitetura A1 permanece em `NO-GO` operacional.**
