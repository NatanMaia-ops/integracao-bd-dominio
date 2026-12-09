# PERF-01 — Otimização de desempenho pós-ME06

**Estado:** implementado e validado localmente (09/12/2026), branch `perf/perf-01-pos-me06` (a partir de `b5f2380`). **Não publicado**: build, imagem e deploy dependem de autorização posterior. Não houve acesso a produção nem a dados reais; todos os dados são sintéticos.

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
- Uma `ValueError` de `functional_status` (valor inválido já recusado na importação) agora afeta contagens de qualquer empresa do mesmo snapshot, não apenas da empresa varrida (falha fechada).
- Carregamentos de snapshot são serializados por processo (por desenho); `/vacations` e PDFs sem filtro continuam caros (fora do escopo: paginação/limite de PDF).
- Cache imutável depende de URLs versionadas; HTML dinâmico continua `no-store`. Compressão de HTML dinâmico não implementada (BREACH).
- Variância de ±10–15% entre execuções na estação de trabalho; conclusões de produção exigem medição no ambiente real após autorização.

## Próxima ação não executada
Revisar o diff, decidir sobre commit/merge e, só depois, build/imagem/deploy (staging primeiro, conforme runbooks ME-05/ME-06).
