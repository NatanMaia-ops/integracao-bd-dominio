# IBD — Requisitos e execução do multiempresa

**Data:** 09/12/2026  
**Estado:** proposta para aprovação do responsável pelo projeto  
**Branch:** `feature/multiempresa`  
**Referência inicial:** `078117f` (ME-01); baseline `c26fef7`.

## 1. Objetivo

Evoluir o IBD de uma operação piloto de empresa única para uma operação com múltiplas empresas explicitamente autorizadas, mantendo consistência, disponibilidade dos últimos dados válidos, isolamento por empresa e compatibilidade com a operação atual. Priorizar entrega funcional e simplicidade. Não ampliar a infraestrutura DevOps.

## 2. Estado inicial

Segundo o relatório de implementação da ME-01, existem parsing de configuração multiempresa, extração com isolamento opt-in de falhas e validação de subconjunto autorizado na dupla leitura. Foram reportados 101 testes aprovados. A integração com o supervisor Windows, a política de importação parcial e a revisão da interface ainda estão pendentes. O relatório não substitui a inspeção do código. ME-01 implementada, não homologada operacionalmente.

DEVOPS-01 a 04 permanecem como base. DEVOPS-05 a 07 suspensos; `STAGING_CD_ENABLED` desabilitado. CI, GHCR e staging no Easypanel permanecem. Implantação manual supervisionada por digest. O gate SQLite do CD automático não é requisito para desenvolver o multiempresa; não presumir que esteja homologado.

## 3. Regras de execução do agente

- Trabalhar na branch `feature/multiempresa`; preservar `main`, produção e configurações operacionais.
- Inspecionar e reutilizar os componentes existentes antes de implementar. Não reimplementar funcionalidades já cobertas.
- Executar ME-02 a ME-04 em sequência sem solicitar aprovação intermediária para decisões técnicas reversíveis dentro deste escopo. Agrupar mudanças relacionadas; evitar documentação e abstrações redundantes.
- Executar testes pertinentes durante o desenvolvimento e regressão completa antes de declarar o conjunto pronto para homologação. Registrar resultados reais, skips, falhas e limitações; não declarar PASS sem evidência.
- Após aprovação deste documento pelo responsável, ficam autorizados commits locais das mudanças dentro do escopo, inclusive atualização controlada das referências SHA-256 auditadas F1-B necessárias ao supervisor, preservando seus controles. Push da branch somente se autorizado pela política vigente ou explicitamente pelo responsável.
- Não acessar VPS, RA-SERVIDOR, banco real ou credenciais reais nesta autorização. Não ativar CD, alterar infraestrutura ou implantar em produção. Usar fixtures sintéticas.
- Interromper somente diante de incompatibilidade de contrato, necessidade de migração irreversível, decisão de negócio não definida, risco de exposição de dados, falha não resolvida ou necessidade de acesso operacional. Não contornar controles para fazer testes passarem.
- Manter um resumo de progresso neste documento ou no registro de estado existente, sem criar um documento por microetapa.

## 4. Requisitos funcionais e técnicos

### ME-01 — Configuração e extração (implementada; verificar integração)

- RF-01: aceitar lista explícita de códigos de empresas autorizadas, validada e sem ambiguidades; rejeitar configuração inválida ou vazia. Não descobrir e incluir automaticamente todas as empresas.
- RF-02: preservar a configuração de empresa única e o comportamento legado por padrão. Reutilizar `ExtractionScope`, `parse_extraction_companies` e os validadores existentes.
- RF-03: extrair dados por empresa, preservando a identificação `codi_emp` e o relacionamento empregado/filial/empresa. Identificadores locais iguais em empresas diferentes não podem colidir.
- RF-04: isolar falhas específicas de empresa, continuar as demais quando seguro e abortar diante de falha global ou impossibilidade de garantir consistência. Se todas falharem, não publicar atualização válida.

### ME-02 — Sincronização e importação

- RF-05: integrar a configuração multiempresa ao fluxo `sync_operacional_windows.py` e ao supervisor `supervise_sqlanywhere17_metadata.py`, preservando `--empresa`, DPAPI, controles ODBC, timeouts e restrições de leitura. Não registrar segredos ou dados pessoais desnecessários.
- RF-06: exigir dupla leitura consistente por empresa, comparando conteúdo canônico e identidade/escopo. Empresa divergente, ausente em uma leitura ou parcialmente extraída não pode ser considerada válida. Não enfraquecer o guard nem prometer isolamento transacional que a fonte não oferece.
- RF-07: atualizar somente empresas com extração integralmente válida. Preservar dados anteriores das empresas com falha ou não incluídas na rodada. Uma empresa validamente extraída com zero funcionários deve atualizar para o estado vazio, sem ser confundida com falha.
- RF-08: manter idempotência, atomicidade das atualizações aceitas e integridade referencial. Impedir regressão temporal por empresa; definir comportamento determinístico para mesma data com conteúdo divergente e rejeitar conflitos não resolvidos.
- RF-09: validar escopo autorizado no produtor e na recepção/importação, usando configuração confiável do lado receptor quando necessária; não confiar apenas na lista declarada pelo remetente. Rejeitar conteúdo fora do escopo e inconsistências entre metadados e registros.
- RF-10: preservar autenticação, validação de integridade, proteção contra replay e compatibilidade do contrato v3. Não alterar silenciosamente sua semântica. Se v3 não representar atualizações parciais com segurança, avaliar snapshots independentes por empresa dentro do contrato existente; se ainda insuficiente, apresentar proposta de evolução e aguardar aprovação.
- RF-11: permitir diagnóstico por empresa (sucesso, falha, última atualização válida), sem expor credenciais ou conteúdo pessoal em logs. Não apresentar dados preservados como recém-atualizados.

### ME-03 — Isolamento e permissões

- RF-12: aplicar escopo autorizado no servidor em todas as consultas, indicadores, endpoints, relatórios e PDFs. A seleção no navegador não constitui autorização.
- RF-13: impedir acesso cruzado por URL, parâmetros, IDs de registros, exportações ou agregações. Usuários sem escopo não recebem dados de empresas; administrador visualiza somente o escopo concedido segundo a política existente.
- RF-14: preservar autenticação, sessão, CSRF e controles de acesso existentes. Revisar chaves, joins, filtros e caches para evitar colisões e vazamento entre empresas.

### ME-04 — Interface multiempresa

- RF-15: disponibilizar seleção de empresa entre as autorizadas; preservar a experiência de usuário com apenas uma empresa. Exibir identificação clara da empresa selecionada.
- RF-16: aplicar a seleção consistentemente ao dashboard, férias, ASOs e respectivos relatórios/PDFs. Preservar layout e regras de negócio atuais; não redesenhar toda a interface.
- RF-17: apresentar última atualização válida por empresa e distinguir dados desatualizados de dados vazios. Exibir falha específica apenas quando houver informação confiável disponível; não inferir falha a partir de ausência de registros.
- RF-18: não incluir visão consolidada de todas as empresas como requisito obrigatório; caso já exista, garantir que agregue exclusivamente empresas autorizadas. Novas funcionalidades de negócio fora deste escopo ficam pendentes de aprovação.

## 5. Matriz mínima de aceite sintético (ME-02 a ME-05)

| ID | Cenário | Resultado esperado |
|---|---|---|
| AC-01 | Configuração legada de uma empresa | Fluxo anterior preservado |
| AC-02 | Três empresas autorizadas, IDs locais coincidentes | Dados completos e separados |
| AC-03 | Falha isolada na empresa 2 | Empresas 1 e 3 atualizadas; empresa 2 preservada |
| AC-04 | Recuperação da empresa 2 | Atualização normal sem perda das demais |
| AC-05 | Empresa válida sem funcionários | Estado vazio atualizado somente nessa empresa |
| AC-06 | Todas falham ou conexão global indisponível | Nenhuma atualização inválida; estado anterior preservado |
| AC-07 | Divergência entre duas leituras | Empresa divergente não publicada como válida |
| AC-08 | Snapshot duplicado, antigo ou conflitante | Sem duplicação ou regressão; conflito tratado com segurança |
| AC-09 | Empresa não autorizada ou registros de outra empresa | Rejeição segura, sem mutação indevida |
| AC-10 | Falha durante importação | Sem estado parcialmente aplicado ou inconsistente |
| AC-11 | Usuários com escopos distintos e sem escopo | Acesso restrito em páginas, APIs, indicadores e PDFs |
| AC-12 | Alteração manual de URL/parâmetro/ID | Nenhum acesso cruzado |
| AC-13 | Troca de empresa na interface | Dados, identificação e relatórios coerentes |
| AC-14 | Empresa com dados preservados após falha | Data da última atualização válida não avança |
| AC-15 | Reinício e reprocessamento | Estado persistente e idempotente |
| AC-16 | Regressão do fluxo A1 e contrato v3 | Testes existentes aprovados ou impedimentos explicitados |

## 6. ME-05 — Homologação integrada

Preparar execução sintética ponta a ponta: extração simulada, supervisor/guard, publicação HTTPS, receiver, importer, SQLite persistente e interface autenticada. Validar a matriz acima, compatibilidade com o piloto, regressão completa e build da imagem. Utilizar CI/GHCR existentes quando a branch e os workflows permitirem; não ampliar DevOps apenas para isso. Se necessário, solicitar autorização específica para publicar e implantar manualmente a imagem por digest no staging existente. Não utilizar dados reais. Registrar digest, testes e limitações. Homologação local não equivale a homologação na VPS.

## 7. ME-06 — Expansão operacional (autorização separada)

Pré-requisitos: ME-05 aprovada; lista real de empresas e escopos confirmada pelo responsável/cliente; backup externo funcional e recuperação verificável; procedimento manual de implantação e rollback compatível com os bancos; janela operacional autorizada; imagem e pacote Windows identificados e validados. Não presumir que a restauração local cubra perda da VPS. Planejar piloto incremental, preservando empresa 6 e monitorando atualização por empresa. Não executar sem aprovação explícita. A expansão não autoriza acesso indiscriminado a todas as empresas do Domínio.

## 8. Entrega esperada e acompanhamento

Ao concluir ME-02 a ME-04, apresentar um único relatório consolidado: requisitos atendidos/pendentes, arquivos e commits, decisões técnicas relevantes, testes executados com resultados, riscos e instruções de homologação. Continuar autonomamente na preparação local de ME-05 se não houver bloqueio. Solicitar intervenção somente nos limites da seção 3.

| Etapa | Estado (09/12/2026) |
|---|---|
| ME-01 | Implementada (`078117f`); integração concluída na ME-02 |
| ME-02 | Implementada localmente; testes sintéticos aprovados; não homologada |
| ME-03 | Implementada localmente (escopo já era aplicado por `AuthorizedSource`; verificado por testes); não homologada |
| ME-04 | Implementada localmente (recência por empresa, identificação da empresa); não homologada |
| ME-05 | **Concluída** em 09/12/2026: homologação local sintética e homologação operacional sintética no staging (VPS) pelo operador; ver "Conclusão operacional da ME-05" |
| ME-06 | Em andamento por subetapas autorizadas: **ME-06.1 (inventário) concluída** em 09/12/2026; ME-06.2 (preparação do release e da medição) em preparação, sem execução; produção e agendamento intocados |

### Resumo de progresso (ME-02 a ME-04)

**Decisões técnicas (reversíveis, registradas):**
- Formato da atualização parcial: um snapshot v3 consolidado contendo só as empresas íntegras; o contrato v3 não mudou. A semântica por empresa fica no importador (`import_company_snapshot`), ativada apenas quando o receptor tem escopo próprio (`--empresas` ou `IBD_IMPORT_COMPANIES`). Sem esse escopo, vale a substituição integral legada (AC-01).
- Migração do SQLite: aditiva. Tabela `company_state` (data de geração e de importação por empresa), criada sob demanda; bancos legados herdam a data do snapshot atual. Não há migração destrutiva; versões antigas do código ignoram a tabela.
- Dupla leitura por empresa (`per_company`): empresa divergente ou ausente em uma passada é excluída; só é inconclusivo se nenhuma empresa for consistente. Empresas que falham em ambas as passadas aparecem como `omitidas`.
- Regressão temporal por empresa: snapshot mais antigo é ignorado (`superseded`); mesma data com conteúdo diferente rejeita o snapshot inteiro (`company_content_conflict`); mesma data e conteúdo é idempotente.
- Escopo no receptor: empresa fora do escopo rejeita o snapshot sem mutação (`company_out_of_scope`).
- Código de saída de `sync_operacional_windows.py --empresas`: 0 todas publicadas, 3 publicação parcial, 2 inconclusivo. Sem `--empresas`, o comportamento legado (empresa 6, saída 0/2) não mudou.
- Interface: recência calculada pela empresa selecionada ou, no agregado, pela menos atualizada das autorizadas; tabela "Atualização por empresa" só com mais de uma empresa. Estado vazio válido ("sem funcionários") distinto de desatualizado. Falha específica por empresa não é exibida no painel: o receptor não registra essa informação de forma confiável (RF-17). O diagnóstico de falha por empresa fica no log do sincronizador (`empresas_publicadas`/`empresas_omitidas`).
- Seleção inicial: sem seleção automática; o comportamento existente foi mantido (ASOs exigem empresa explícita).
- Hash SHA-256 do supervisor (LF): `8a3554250238bbb98b1b08a0dd64dc096393a82ec3ebbe509e591bd8ab4f3f35`. Nenhum manifesto do repositório impõe o hash anterior; o valor citado em `docs/projeto/DECISOES.md` (D216-07) já divergia do baseline `c26fef7` e não foi alterado.

**Testes (sintéticos, Windows, execução local):** `tests/test_me02_sync_import.py` (19), `tests/test_me03_me04_web.py` (7). Regressão completa: 3157 aprovados, 129 ignorados (específicos de POSIX/Docker/plataforma), 0 falhas.

**Limitações:** nada foi exercido contra SQL Anywhere, VPS ou HTTPS reais; o receiver HTTPS não foi alterado (já valida o escopo por credencial); homologação ponta a ponta é a ME-05. O receptor em produção precisa ser configurado com o escopo para ativar a importação por empresa.

### Resultado da ME-05 (homologação integrada local, 09/12/2026)

- **Imagem:** `ibd-me05:local`, build local do `Dockerfile` do repositório a partir de `25a7ac0` (+ Compose alterados nesta etapa), ID `sha256:8c68b82577600bd431a2a7f78b78d57083fa75c62c194dc36a794ece8a604018`. Não houve push ao GHCR, digest de registro nem uso de CI.
- **Smoke A1 legado** (`scripts/devops/smoke_a1_compose.py`, sem escopo no receptor): `DEVOPS_A1_COMPOSE_SMOKE=PASS` (receiver, importer sem rede, web, manutenção, compatibilidade dos três SQLite por UID).
- **Smoke multiempresa** (`scripts/devops/smoke_me05_multicompany.py`): `ME05_INTEGRATED_SMOKE=PASS (20/20)`. Cadeia real em containers: publicação HTTPS via proxy TLS interno -> https-receiver -> inbox -> importer (`network_mode: none`) -> SQLite -> web em modo individual e PDFs, sem portas publicadas. Cobertura:
  - ativação explícita: Compose passa `IBD_IMPORT_COMPANIES` (vazio = legado); com a variável ausente o importer substitui o banco inteiro (AC-01) e, ao ativá-la, o mesmo banco migra de forma aditiva;
  - AC-02, AC-03/14, AC-04, AC-05, AC-08, AC-09, AC-10 (falha real de gravação com painel somente leitura, painel idêntico, recuperação na rodada seguinte), AC-11, AC-12, AC-13, AC-15 (reprocessamento e reinício do web);
  - usuários `scope1`, `scope12`, `noscope` e administrador com empresas 1 a 4: cada um vê somente seu escopo em páginas, indicadores e PDFs, inclusive por URL alterada.
- **Regressão local completa:** 3158 aprovados, 129 ignorados, 0 falhas.
- **Cobertura por testes unitários/locais, não pela cadeia integrada:** AC-06 e AC-07 (extração e dupla leitura por empresa, em `tests/test_me02_sync_import.py` e `tests/test_me05_local_e2e.py`), porque o produtor roda no Windows com SQL Anywhere/DPAPI. AC-16: contrato v3 e fluxo A1 cobertos pela regressão e pelo smoke A1.
- **Mudança operacional proposta:** `IBD_IMPORT_COMPANIES` em `deploy/i25/compose.json` e `deploy/staging/compose.easypanel.yml` (padrão vazio, sem efeito até ser definido). O staging só muda se essa variável for configurada e uma nova imagem for implantada manualmente.

**Impedimentos e limitações restantes (ME-05):**
1. O produtor Windows (`sync_operacional_windows.py --empresas`, supervisor, DPAPI, ODBC, SQL Anywhere) não foi exercido de ponta a ponta; só por mocks e fixtures SQLite. A emissão ao receiver foi simulada por um cliente HTTPS sintético com o mesmo `https_client`.
2. A recência "desatualizado" por empresa não pôde ser observada na cadeia integrada (exigiria 48 h); está coberta em `tests/test_me03_me04_web.py`.
3. Implantação manual no staging ainda não executada (exige autorização específica); o artefato candidato consta abaixo.
4. A homologação local não equivale à da VPS. Para a ME-06 permanecem os pré-requisitos da seção 7.

### Candidato à homologação (SHA e digest publicados, 09/12/2026)

- **SHA:** `a4db20d65b210f4baf0b0729812eedd08d563019` (branch `feature/multiempresa`, enviada ao remoto; a única adequação de workflow foi incluir a branch nos gatilhos de push de `ci.yml` e `build-ghcr.yml`; CD continua desabilitado).
- **Digest imutável (GHCR):** `ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:fd2c4a1a1f55a2e2942da4eb926c4f1e9829ff4701e427c89771129debb0c70c` (tag `sha-a4db20d6…`; SBOM e provenance gerados; `linux/amd64`).
- **CI (run 48330246010): sucesso.** Ubuntu: 3036 aprovados, 251 ignorados (+ 82 aprovados, 14 ignorados, 1 xfail nos testes efêmeros). Windows: 3167 aprovados, 120 ignorados (+ 77 aprovados, 20 ignorados). Gitleaks: passou. Ruff (informativo): falhou com 625 apontamentos; não comparado com o baseline.
- **Build GHCR (run 48330246169): sucesso.** Smoke A1 na imagem local, gate de CI do mesmo SHA e verificação do digest publicado (`PUBLISHED_ARTIFACT_HOMOLOGATION=PASS`).
- **Smoke multiempresa contra o artefato baixado por digest** (`docker pull` autenticado; `scripts/devops/smoke_me05_multicompany.py --image <digest>`): `ME05_INTEGRATED_SMOKE=PASS (20/20)`, mesmos cenários e resultado da imagem local. Imagem executada: `sha256:fd2c4a1a…0c70c`, `linux/amd64`.
- **Não executado:** implantação no staging ou em produção; produtor Windows contra SQL Anywhere real.

### Ensaio local de rollback (imagem baseline x painel multiempresa, 09/12/2026)

Imagem anterior: `ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636` (baixada por digest; confirmado que não contém `import_company_snapshot`). Candidata: `…@sha256:fd2c4a1a…0c70c`. Volumes Docker descartáveis, dados sintéticos, 9/9 verificações aprovadas. Ensaio no nível das funções do código dentro das imagens (`load_snapshot`, `StoredSource`, `import_snapshot`, `import_company_snapshot`) sobre o mesmo arquivo SQLite; não passou pelo web, importer containerizado nem receiver da imagem antiga.

| Verificação | Resultado |
|---|---|
| Painel legado criado pela imagem antiga, depois backup, depois upgrade pela candidata em modo multiempresa (parcial + recuperação) | Painel com 3 empresas e `company_state` das 3 |
| **Leitura pela imagem antiga** do painel multiempresa | **Compatível**: mesmas empresas, funcionários, férias e ASOs; `quick_check` ok; `update_state` "Atualizado". A tabela `company_state` é ignorada |
| **Importação legada** (imagem antiga) sobre o painel multiempresa | Executa sem erro |
| Perda de dados das demais empresas | **Confirmada**: a importação legada substitui todo o painel; um snapshot só da empresa 1 removeu as empresas 2 e 3 |
| Efeito colateral na candidata | `company_state` das empresas removidas permanece (órfão): reimportar um snapshot mais antigo que esse estado é rejeitado (`stale_snapshot`); um snapshot mais novo repovoa normalmente |
| **Restauração do backup anterior à atualização** | Imagem antiga lê o estado legado íntegro; a candidata volta a operar sobre o backup restaurado e refaz a migração aditiva |
| Restauração de um backup multiempresa | Candidata lê sem perda |

**Conclusão e regra de rollback.** A imagem antiga lê o painel multiempresa, mas **não é plenamente compatível**: sua importação legada apaga as empresas não incluídas no snapshot e deixa estado órfão. Portanto:
1. O backup dos volumes feito antes da atualização é **procedimento obrigatório de rollback**; não basta trocar o digest.
2. Em rollback para a imagem anterior, o importer antigo **não pode rodar** sobre um painel que já recebeu dados multiempresa; restaurar o backup (ou, se a imagem antiga permanecer só leitura, manter o importer parado) antes de reabilitar a importação.
3. Dados recebidos depois do backup são perdidos no painel e precisam ser republicados pelo produtor.
4. Nenhum mecanismo de rollback foi criado e o código não foi alterado para compatibilidade retroativa.

### Conclusão operacional da ME-05 (staging, 09/12/2026)

Executada pelo operador na VPS de **staging**, com dados exclusivamente sintéticos (empresas 1 Empresa Alfa, 2 Empresa Beta, 3 Empresa Gama; empresa 6 fora do escopo sintético; usuários `staging-admin` 1,2,3, `staging-alfa` 1, `staging-beta-gama` 2,3, `staging-noscope` nenhuma). Evidências **informadas pelo operador**; este agente não acessou a VPS.

**Candidata:** SHA `a4db20d65b210f4baf0b0729812eedd08d563019`; imagem `ghcr.io/natanmaia-ops/integracao-bd-dominio@sha256:fd2c4a1a1f55a2e2942da4eb926c4f1e9829ff4701e427c89771129debb0c70c`; baseline de rollback `…@sha256:d5e40da7b8e0435356db7a61cfd1e8ad1bf4f101cc6ee673a02695313af71636`.

| Verificação | Resultado |
|---|---|
| Cenários S1–S9 | 9/9 PASS |
| D.6 — perfis de usuário | quatro perfis aprovados |
| PDFs autorizados | 12 com conteúdo correto (texto extraído com Poppler 24.02.0) |
| PDFs fora do escopo | 12 solicitações sem dados ou nomes de empresas não autorizadas |
| D.7 | `D7_FINAL_VALIDATION=PASS`; `A1_STATE_VERIFICATION=PASS`; `STAGING_A1_VERIFY=PASS` |
| Ambiente | proxy TLS temporário removido; web e receiver saudáveis; rede interna validada; produção saudável na verificação D.7 |
| Backups | `20261209T153923Z-pre-upgrade` e `20261209T154956Z-pre-escopo`, na VPS e na estação (`C:\Projetos\ibd-staging-backups`); `BACKUP_PRE_ESCOPO=PASS`; `OFFSITE_PRE_ESCOPO=PASS (10/10)` |

**Persistência no Easypanel (correção do commit `4d3dc24`).** As variáveis de interpolação usadas na homologação não estavam presentes na interface do Easypanel (possivelmente nunca salvas); **não classificado como defeito comprovado do Easypanel**. O commit `4d3dc248127fe00137fcb909f3e867c8ae33f147` passou a fixar em `deploy/staging/compose.easypanel.yml` a imagem candidata como padrão e `IBD_IMPORT_COMPANIES: "1,2,3"`. Deploy feito pelo repositório, sem exportação manual: `SOURCE_COMMIT=PASS`, `PERSISTENT_IMAGE=PASS`, `PERSISTENT_SCOPE=PASS`, `PANEL_PRESERVED=PASS`, `EASYPANEL_PERSISTENCE=PASS`. O repositório é a única fonte de configuração do staging.

**Workflows do commit `4d3dc24`:** CI `48345718412` = success (Gitleaks, testes Windows e Ubuntu: success; job informativo Ruff: failure, não bloqueante e não comparado com o baseline). GHCR `48345718623` = success. Esse build publicou uma imagem nova para o SHA `4d3dc24` **que não foi implantada nem homologada**; o staging continua na imagem `fd2c4a1a…`, cujo código é idêntico (o commit só alterou o Compose). CD segue desabilitado.

**Regra de rollback (reafirmada).** Rollback para a baseline exige, antes de reativar o importer legado, restaurar o backup correspondente (`pre-upgrade`) **e** a configuração anterior do Compose; variáveis não bastam, pois o escopo está fixo no arquivo.

**Limitações remanescentes da ME-05:** a restauração de backup **não foi exercida na VPS** (apenas backup, verificação e cópia externa; o ensaio de restauração foi local); o produtor Windows (DPAPI, ODBC, SQL Anywhere) não foi exercido de ponta a ponta; a defasagem por empresa ("desatualizada") foi observada apenas em testes unitários/web, não na cadeia integrada; produção não foi alterada.

**Encerramento:** critérios da seção 6 atendidos (execução sintética ponta a ponta, matriz de aceite, regressão, build/CI/GHCR, digest registrado, implantação manual autorizada no staging, limitações registradas). ME-05 encerrada, sujeita à aprovação deste registro.

**Pendências para iniciar a ME-06 (ainda sem autorização):**
- *Bloqueadores (pré-requisitos da seção 7):* (1) lista real de empresas e escopos confirmada pelo responsável/cliente, incluindo a regra para a empresa 6 (escopo de produção com a empresa 6 preservada; ativar `IBD_IMPORT_COMPANIES` muda a semântica de importação de substituição integral para por empresa); (2) imagem e pacote Windows identificados e validados, com o produtor exercido contra SQL Anywhere (fora do escopo desta homologação sintética); (3) janela operacional e autorização expressa; (4) backup externo e restauração verificáveis para o ambiente de produção (no staging a cópia externa passou; a restauração na VPS ainda não foi ensaiada); (5) procedimento de implantação e rollback de produção aprovado (o runbook cobre o staging).
- *Melhorias opcionais:* ensaiar a restauração do backup no staging; comparar o job Ruff informativo com o baseline; avaliar se o build GHCR deve continuar disparando em `feature/multiempresa`; exibir falha específica por empresa no painel (RF-17, hoje só no log do sincronizador); versionar o runbook e remover o arquivo local `.tgz`; corrigir a referência de hash em `docs/projeto/DECISOES.md` (D216-07).

### ME-06.1 — Inventário real das empresas do Domínio (RA-SERVIDOR, 09/12/2026)

Executada pelo operador, somente leitura, com o pacote independente `ibd-inventario-me06` (commit 5edab16, manifesto SHA-256 com 99/99 arquivos conferidos), reutilizando o modo `listar-empresas` do supervisor, a credencial DPAPI e o ODBC operacionais; a credencial não foi migrada nem alterada e nada foi publicado. Evidências informadas pelo operador; este agente não acessou o RA-SERVIDOR.

- Resultado: `EXIT_CODE=0`; **131 empresas** em 2 páginas; empresa 6 presente. Última execução da tarefa `IBD-Sincronizacao-Operacional` (13h): `LastTaskResult=0`.
- Códigos: 1 a 98; 9996, 9999, 10000 a 10007, 10051 a 10059, 10101 a 10109, 10151, 10152, 10211, 99999 e 100016.
- Ambiente confirmado: Python `C:\IBD\production\.venv\Scripts\python.exe` (compartilhado entre releases); release `C:\IBD\productionelease-5edab16`; credencial `C:\IBD\production\sync-runtime\credentials.dpapi`; identidade operacional confirmada por comparação de SIDs.
- Decisão do responsável: o cliente deseja sincronizar todas as empresas do Domínio; a empresa 6 é preservada; o painel mantém o endereço atual. As **131 empresas são o escopo candidato**, sem exclusões por suposição. Nenhuma situação cadastral nem contagem de funcionários foi obtida (inventário só de códigos).

**Compatibilidade dos códigos (ME-06.2, verificação local sintética com os 131 códigos reais, sem dados reais):** aceitos pelo parser/validador de escopo do produtor, pelo escopo do importer (`IBD_IMPORT_COMPANIES`), pela importação por empresa e `company_state` (inclui 100016 e 6), pelas permissões de usuário por empresa e pela credencial do receiver; um receptor sem a empresa 100016 rejeita o snapshot inteiro (`company_out_of_scope`). Modelo de tamanho v3 sintético: cerca de 565 bytes por funcionário (2 aquisitivos e 1 ASO), logo 16 MiB comportam cerca de 29 mil funcionários no total (média de 226 por empresa em 131 empresas); o tamanho real dependerá do cliente e **não foi medido**.

### ME-06.3 — Medição real (RA-SERVIDOR, 09/12/2026)

Medição somente leitura, sem publicação (pacote `ibd-medicao-me06`, EXIT 0): 131 empresas em 4,05 s; 286 funcionários, 612 férias, 408 ASOs; memória de commit 24,9 MiB, working set 39,3 MiB; snapshot avaliado 246.402 B (payload 225.055 B) frente ao limite de 16 MiB; 0 empresas omitidas, nenhum limite atingido; situação 150 ativos/134 desligados/1 afastado/1 desconhecida. Decisões do responsável: manter as 131 empresas em um único escopo, sem lotes; manter os limites atuais de memória e snapshot e a frequência horária; preservar as regras funcionais de férias/ASO; não excluir empresas vazias ou códigos especiais por suposição.

### ME-06.4 — Preparação da implantação em produção (09/12/2026; nada executado em produção)

Preparado: (a) `docs/homologacao/me06-runbook-producao.md` — inventário somente leitura, backup coordenado com verificação e cópia externa cifrada, atualização Linux, sequência Linux→Windows, permissões, reconciliação e rollback; (b) pacote Windows `ibd-windows-me06` (release `70436b6`, `empresas.csv` com 131 códigos, `1-preparar`/`2-ativar`/`3-reverter`, manifesto SHA-256), testado localmente com tarefa agendada fictícia (simulação, ativação e reversão restauram a ação original; a credencial nunca é tocada); (c) teste direcionado `tests/test_me06_panel_131.py` (painel e PDFs com 131 empresas sintéticas, escopos de usuário e reconciliação de contagens: 6 passaram).
Imagem candidata: todos os commits que compõem a produção conhecida (`fa97eb8`, `5edab16`, `5ccb283`) são ancestrais de `a4db20d`; por isso a candidata preserva as correções atuais. Se a imagem em produção for anterior a `5ccb283`, a atualização trará também as mudanças já homologadas de interface e regras de férias/ASO.
Validação local complementar: `1-preparar.ps1` executado do início ao fim com Python real (venv) e configuração DPAPI sintética (`PREPARAR=PASS`, `configuracao_valida`, credencial intacta). EXIT 3 da sincronização é resultado parcial, nunca aprovação da implantação; a reconciliação usa as contagens da primeira extração operacional, e os números da ME-06.3 ficam como referência histórica.
Pendências para o operador (não verificáveis sem acesso): commit/digest da imagem hoje em produção, agendador do importer, usuários e permissões atuais, destino da cópia externa. O escopo administrativo das empresas novas só pode ser provisionado após a primeira importação. Cron/timer do importer deve permanecer desligado até a primeira importação validada.

## 9. Decisões ainda não fechadas

Formato interno da atualização parcial (snapshot individual ou consolidado compatível com v3), necessidade de migração do painel, lista real de empresas e usuários, política de seleção inicial quando houver múltiplas empresas e estratégia de expansão. O agente pode escolher defaults reversíveis de interface, mas deve registrar a escolha. Mudanças de contrato, escopo real e migrações com impacto operacional exigem aprovação. Este documento consolida os requisitos discutidos e acrescenta critérios de aceite propostos; não certifica o código nem autoriza operações reais.
