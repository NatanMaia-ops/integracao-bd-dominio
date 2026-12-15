# PERF-01 — Otimização de desempenho pós-ME06

**Estado:** implementado, commitado e validado localmente (09/12/2026), branch `perf/perf-01-pos-me06` (a partir de `b5f2380`). **Sem merge, push, build, imagem ou deploy**: dependem de autorização posterior. Não houve acesso a produção nem a dados reais; todos os dados são sintéticos.

## Requisitos (autorizados) e resultado
| Item | Requisito | Resultado |
|---|---|---|
| A | Eliminar a duplicidade de `vacation_avos`; não calcular prazos proporcionais no dashboard; resultados idênticos | `select_vacations(details=False)` no dashboard; `vacation_proportional_days(..., avos=)` reaproveita o valor. Equivalência com o comportamento anterior testada em ~600 linhas de borda × 4 datas-base. |
| B | Não desserializar o snapshot onde não é usado; sem I/O bloqueante no event loop; consistência por requisição preservada | `/static/*`, `/preferences/theme` e `/login` **anônimo** não carregam snapshot (estáticos também não tocam a sessão). **`/health` mantém o carregamento**: é o healthcheck do contêiner e continua falhando com snapshot ilegível. O carregamento das demais rotas roda em thread (`run_in_threadpool`), uma carga por vez (`Lock`), uma por requisição. |
| C | Cache HTTP só para estáticos públicos versionados; `no-store` no restante; ETag/Last-Modified/304; MIME WOFF2; CSP e cabeçalhos | Só `/static/<arquivo>?v=<sha256[:16] do conteúdo>` com hash correto recebe `public, max-age=31536000, immutable` (200 e 304). Sem `v`, `v` errado, `v` de outro arquivo, 404, dinâmicas e erros: `no-store`. `font/woff2` registrado. CSP/nosniff/referrer inalterados; `Vary: Cookie` deixa de ser emitido nos estáticos. |
| D | Contagens por empresa em uma passagem; sem metadados redundantes; isolamento preservado | Funcionários e desconhecidos por empresa calculados uma vez por versão fixada; validação v3 uma vez por requisição; lista de empresas autorizadas resolvida uma vez em `metadata_for`. |

Arquivos: `report_rules.py`, `web.py`, `stored_data.py`, `company_access.py`, `templates/base.html`, `templates/login.html` (`static_url`), `static/app.css` (hash da fonte na `url()`), `tests/test_perf01.py` (novo, 28 testes), `tests/test_i22_end_to_end.py` (1 asserção, ver Riscos).

## Validação
- Direcionados: `test_perf01.py` 28 passed; `test_i22_end_to_end.py` e `test_me06_panel_131.py` passed.
- Regressão completa: **3192 passed, 129 skipped, 0 failed** (Windows, CPython 3.12.14).
- Benchmarks: baseline sintética 131 empresas / 286 funcionários / 612 férias / 408 ASOs (380 KiB), **autenticação individual (IdentityStore)**, Windows, Python 3.12, um worker uvicorn em loopback, cliente na mesma máquina. Scripts fora do repositório (scratchpad da sessão). Em processo: mediana de 3 execuções alternadas antes/depois (n=30–40 por rota; PDF de férias n=5). Concorrência: 8 conexões keep-alive, cliente em malha fechada, 0 erros em todos os cenários.

### Em processo — p50 (ms), antes → depois
| Rota | antes | depois | Bytes (antes → depois) |
|---|---|---|---|
| `/health` | 12,3 | ~12 (inalterado, por desenho) | 35 |
| `/login` | 13,1 | 6,7 | 3939 → 3977 |
| `/static/app.css` | 13,8 | 6,1 | 34 KB |
| `/static/fonts/InterVariable.woff2` | 15,6 | 8,2 | 352.240 |
| `/` (dashboard) | 54,5 | 21,7 | 53.997 → 54.073 |
| `/vacations` (131 empresas) | 72,8 | 58,9 | 361 KB → 361 KB |
| `/vacations?company=6` | 47,6 | 30,7 | 29.982 → 30.058 |
| `/asos?company=6` | 23,3 | 19,9 | ~26,8 KB |
| `/vacations.pdf` | 1060 | 823 | ~126 KB |
| `/asos.pdf?company=6` | 33,7 | 31,5 | ~44 KB |

### Concorrente (8 conexões, uvicorn) — antes → depois
| Cenário (requisições) | req/s | p50 ms | p95 ms |
|---|---|---|---|
| Fonte, 1200 req (422 MB) | 70 → 279 | 107 → 28 | 150 → 38 |
| Dashboard autenticado, 480 req | 17,4 → 43,2 | 451 → 175 | 504 → 216 |
| `/vacations?company=6`, 480 req | 22,8 → 33,4 | 349 → 232 | 391 → 273 |
| Página completa (HTML+CSS+fonte+SVG), 960 req | 42 → 99 | CSS 190 → 4; fonte 135 → 8; `/` 250 → 293* | `/` 352 → 329 |
| Misto 4 dashboard + 4 estáticos, 800 req | 42 → 107 | `/` 254 → 100; fonte 71 → 25 | `/` 293 → 461*; fonte 532 → 52 |

\* Malha fechada: com os estáticos respondendo muito mais rápido, mais dashboards competem pelo único worker; a vazão total dobrou, mas o p50/p95 do dashboard nesses dois cenários mistos não melhorou de forma uniforme (p95 do misto piorou). Não medido: TLS, proxy, navegador real, snapshot v3, hardware de produção. Em navegador, estáticos versionados em cache deixam de ser baixados nas visitas seguintes (~386 KB por página).

Achado durante a medição: carregar o snapshot em threads **sem** serialização piorou `/vacations?company=6` sob concorrência (340 → 445 ms p50, reproduzido duas vezes) por disputa do GIL; o `Lock` em `load_pinned` eliminou a regressão (→ 199–232 ms).

## Riscos residuais e mudanças de comportamento
- `/login` anônimo deixou de falhar quando o snapshot é ilegível ou de versão incompatível; as páginas de dados continuam falhando fechadas (erro 500). `test_legacy_default_startup_reads_v1_and_rejects_v3` foi ajustado: `/login` responde 200 e o redirecionamento pós-login/`/` levanta `ValueError`.
- O hash da fonte em `app.css` é textual; `test_woff2_mime_and_hash_in_css_match_content` falha se divergir. Alterar a fonte exige atualizar a `url()`.
- Contagens: a falha por situação funcional inválida continua confinada à empresa consultada (ver *Validações complementares*).
- Carregamentos de snapshot são serializados por processo (por desenho); `/vacations` e PDFs sem filtro continuam caros (fora do escopo: paginação/limite de PDF).
- Cache imutável depende de URLs versionadas; HTML dinâmico continua `no-store`. Compressão de HTML dinâmico não implementada (BREACH).
- Variância de ±10–15% entre execuções na estação de trabalho; conclusões de produção exigem medição no ambiente real após autorização.

## Validações complementares (pedido de 09/12/2026)
**1. Login/health.** `/login` anônimo, `/static/*` e `/preferences/theme` não leem o snapshot; **`/health` foi revertido ao comportamento original** (é o healthcheck do contêiner em `deploy/*/compose`; ganho de otimizá-lo é nulo a cada 30 s). Com snapshot corrompido (arquivo inválido), versão incompatível, linha corrompida ou tabela de metadados ausente: login e logout funcionam (identidade vem de outro banco), usuário sem módulo recebe 403, anônimo é redirecionado, usuário desativado perde a sessão; **`/`, `/vacations`, `/asos` e os PDFs retornam 500 sem dados e `/health` retorna 500** (`tests/test_perf01_semantics.py`, 87 testes). Contrato de `/health` em snapshot legível inalterado (`{"status":"ok","mode":"persistent"}`, `no-store`). Justificativa do ajuste em `test_i22_end_to_end.py`: a asserção exigia que `/login` falhasse com v3 incompatível, dependência acidental do middleware; agora exige `/login` 200 e falha fechada no redirecionamento pós-login/páginas de dados.

**2. Snapshot v3** (baseline sintética idêntica, `fonte_aso=monitoramento_saude`, IdentityStore). O baseline `b5f2380` **revalida o v3 inteiro a cada acesso à fonte fixada** (`StoredSource._snapshot`, ~136 vezes por dashboard) e bloqueia o event loop; o candidato valida uma vez por requisição.
| Em processo, p50 ms | antes | depois |
|---|---|---|
| `/` | 4021 | 59,5 |
| `/?company=6` | 3617 | 63,5 |
| `/vacations` | 1072 | 96 |
| `/vacations?company=6` | 1009 | 46,6 |
| `/asos?company=6` | 1049 | 35,9 |
| `/login` · estáticos · `/health` | 34 · 22–25 · 21 | 4,8 · 6–8 · 22 |
| `/vacations.pdf` · `/asos.pdf?company=6` | 1955 · 92 | 833 · 52 |

8 conexões (n pequeno no baseline por causa do tempo): dashboard 0,2 → 16,7 req/s (p50 32,4 s → 0,48 s); `/vacations?company=6` 1,0 → 15,3 req/s; fonte 45 → 162 req/s. Taxa de chegada fixa 0,2 dashboard + 2 estáticos/s (20 s): p95 9,8 s → 41 ms e atraso máximo do loop 4,8 s → 22 ms. Candidato sozinho (15 s por taxa, 0 erros): 8+24/s p95 54 ms; 14+42/s p95 52 ms; 22+66/s saturado (p95 2,1 s, fila no lock, p50 da carga 1058 ms contra 49 ms de execução). Importação concorrente: 4 leitores × 12 importações v3 (`tests/test_perf01_v3_concurrency.py`): cada resposta contém uma única geração, nenhum leitor vê geração mais antiga após uma mais nova, e a requisição seguinte à última importação já mostra os dados novos.

**3. Cauda do dashboard no cenário misto (293 → 461 ms).** Era artefato da malha fechada: com estáticos 4× mais rápidos, os 4 trabalhadores de estáticos servem 3,9× mais requisições e disputam CPU/GIL com os 4 dashboards. Com **taxa de chegada igual** (v1, 15 s, 0 erros, `bench_http.py --mode open`):
| Chegada (dashboard+estáticos /s) | vazão atendida | p95 geral | `/` p50 / p95 |
|---|---|---|---|
| 8+24 | 32,1 → 32,1 | 78,7 → 25,6 ms | 66,7/92,9 → 22,7/36,2 ms |
| 14+42 | 47,0 → 56,1 | 3537 → 29,4 ms | 1317/2973 → 23,7/34,7 ms |
| 22+66 | 42,7 → 88,1 | 15936 → 38,1 ms | 8478/15515 → 25,3/52,6 ms |
O baseline satura a ~14 dashboards/s (fila de segundos); o candidato absorve 22/s. Contenção do lock desprezível: tempo total da carga − execução, p50 0,5 ms / p95 0,6 ms; atraso do event loop p95 0–5 ms (baseline: p95 até 115 ms, máximo 227 ms, pois carrega o snapshot no loop). Sem aumento de workers nem cache global.

**4. Isolamento de falhas das contagens.** A revisão confirmou a regressão: a passagem única levantava `ValueError` para qualquer empresa do snapshot. Corrigido: a falha fica confinada à empresa (`invalid` por empresa em `StoredSource._employee_counts`); `unknown_employee_count(s)` só levanta se uma das empresas consultadas for inválida, `company_status_rows` não é afetado (como antes). 3×5×5 combinações de empresa inválida × escopo × consulta batem com o oráculo da varredura anterior. Garantias na origem: `import_snapshot` e `import_company_snapshot` rejeitam situação funcional inválida (`validate_snapshot`), e `load_snapshot` revalida v3 na leitura; v1/v2 só chegam inválidos por adulteração do SQLite. Falha fechada preservada.

**5. Reprodutibilidade.** `scripts/perf/`: `synthetic_baseline.py` (dados sintéticos v1/v3 + IdentityStore, senha gerada na execução em `meta.json` fora do repositório), `bench_http.py` (`inproc`, `closed`, `open` com taxa fixa e sonda de loop lag/lock via `server_probe.py`) e `compare.py`. Baseline para comparação: `git archive b5f2380 src | tar -x -C DIR` e `--src DIR/src`.

Limites: Windows/loopback/um worker, cliente na mesma máquina, sem TLS/proxy/navegador; variância 10–15%; códigos de empresa 1–131 sintéticos nos scripts novos (as tabelas v1 acima, de `Em processo` e `Concorrente`, usaram códigos do teste ME-06).

## Próxima ação não executada
Revisar o diff, decidir sobre commit/merge e, só depois, build/imagem/deploy (staging primeiro, conforme runbooks ME-05/ME-06).
