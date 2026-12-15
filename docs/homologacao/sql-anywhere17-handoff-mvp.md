# Integração BD Domínio — Handoff para implementação do MVP

**Registro:** 26/11/2026  
**Fase:** encerrar descoberta inicial do esquema e iniciar adaptação controlada do extrator existente  
**Destino:** Codex operando no repositório local de desenvolvimento `C:\Projetos\integracao-bd-dominio`.

## 1. Decisão de implementação

**Não criar um sistema paralelo.** Inspecionar e aproveitar os módulos Python existentes antes de editar. A integração de `bethadba.geempre` com `bethadba.gemunicipio` é um **candidato de fonte**, não o contrato final de relatórios.

Prioridade do projeto: entregar MVP operacional essencial com segurança e integridade, adiando refatorações gerais, funções extras e auditorias estruturais não bloqueantes. Revisão global de escalabilidade, manutenção e segurança deve ocorrer antes da entrada em produção contínua, após implementar as correções prioritárias.

Critérios de arquitetura: segurança, integridade, confiabilidade, escalabilidade, manutenibilidade, custo, complexidade e compatibilidade. Separar responsabilidades de conexão, SQL, mapeamento, controle de escopo, snapshots e transporte.

## 2. Repositório e proteção do trabalho existente

No `git status --short` enviado pelo usuário havia **muitas modificações e arquivos não rastreados**, incluindo módulos centrais (`config.py`, `extractor.py`, `sync.py`, `sender.py`, `consistent.py`, `employees.py`, `web.py`) e testes. Portanto:

- NÃO executar `git reset --hard`, `git clean`, checkout destrutivo, sobrescrever arquivos sem ler diff, nem descartar mudanças do usuário.
- NÃO presumir que o código em `HEAD` corresponde ao estado atual de trabalho.
- Antes de implementar, ler `AGENTS.md`, instruções locais, alterações não commitadas e os testes relevantes.
- Não criar commit sem pedido expresso; evitar alterar arquivos fora do escopo.
- Ao propor mudança, entregar **arquivos completos** quando houver substituição manual de scripts, conforme preferência explícita do usuário.

Arquivos existentes identificados por `git ls-files`, sem análise ainda do conteúdo:

| Módulo | Caminho | Responsabilidade a confirmar |
| --- | --- | --- |
| Banco | `src/integracao_bd_dominio/database.py` | conexão/acesso |
| Consultas | `src/integracao_bd_dominio/queries.py` | SQL |
| Extração | `src/integracao_bd_dominio/extractor.py` | obtenção e transformação |
| Política ODBC | `src/integracao_bd_dominio/odbc_policy.py` | segurança e limites |
| Configuração | `src/integracao_bd_dominio/config.py` | parâmetros |
| Sincronização | `src/integracao_bd_dominio/sync.py` | orquestração |
| Envio | `src/integracao_bd_dominio/sender.py` | transporte |
| Snapshots | `src/integracao_bd_dominio/snapshots.py` | integridade e armazenamento |
| Testes | `tests/test_database.py`, `test_queries.py`, `test_extractor.py`, `test_odbc_policy.py`, `test_sync.py`, `test_sender.py` | regressões |

Outros componentes do projeto incluem FastAPI/painel, PDFs e regras de relatórios; **não presumir que o cadastro de empresas é o único dado de negócio do MVP**. Confirmar com os contratos atuais.

## 3. Descobertas de banco a considerar

Ler o documento irmão `sql-anywhere17-validacao-real-2026-11.md` antes de alterar código. Resumo:

- SQL Anywhere 17 com Python/pyodbc 64 bits validado, conexão DSN-less com `UID`/`PWD` nomeados e separados.
- `EXTERNO` executa `SELECT`, mas perfil efetivamente read-only ainda não comprovado.
- `bethadba.geempre`: chave primária `codi_emp`, 12 campos de cadastro testados em projeção e amostra de 5 registros.
- `bethadba.gemunicipio`: chave primária `codigo_municipio`; join candidato `geempre.codigo_municipio = gemunicipio.codigo_municipio` funcionou em 5/5 registros da amostra.
- `geempre.cida_emp` estava vazio em 5/5; `geempre.codi_mun` vazio em 5/5; não usá-los como única fonte de município sem evidência nova.
- Verificar normalização, mapeamento e nomes de colunas usados pelo extrator existente.

## 4. Plano mínimo — próximo ciclo com Codex

1. **Analisar sem modificar**: `AGENTS.md`, docs de contratos e relatórios, `database.py`, `queries.py`, `extractor.py`, `odbc_policy.py`, `config.py`, `sync.py`, `sender.py`, testes e `git diff` dos arquivos relevantes. Mapear fluxo real, parâmetros de origem e contratos de saída.
2. **Diagnosticar lacuna de esquema**: confrontar SQL atual e colunas requeridas com catálogo real observado. Identificar necessidade de outros módulos/tabelas; não inventar colunas.
3. **Propor mudança mínima**: adaptar conexão/configuração ao ambiente SQL Anywhere e consultas reais somente dentro dos contratos necessários. Reutilizar componentes de limite, leitura segura, snapshots, integridade e transporte.
4. **Implementar em laboratório** após aprovação da proposta, com testes sintéticos/mocks; sem acesso remoto/produção neste ciclo.
5. **Validar**: testes existentes e novos casos para join, município ausente, campos vazios, caracteres, chave empresarial, integridade, paginação e privilégio insuficiente. Não incluir PII real em fixtures.
6. **Homologar posteriormente** no ambiente autorizado: limites de volume e duração, política de leitura, perfil da conta, amostra validada por usuário do cliente, contrato dos relatórios, sender/SFTP, recuperação e monitoramento. Só então liberar operação contínua.

## 5. Pendências bloqueantes pré-produção

- Verificar privilégios efetivos de usuário/funções/objetos; funções com nome `_somenteconsulta` não bastam como evidência de acesso exclusivamente de leitura.
- Confirmar escopo da extração e autorização para dados pessoais/cadastrais, colunas e frequência.
- Definir consistência de leitura, paginação por chave estável (`codi_emp`) quando aplicável, checkpoint e comportamento perante alterações concorrentes.
- Confirmar semântica de `stat_emp`, `dcad_emp` e demais campos necessários; validar FK/índices e cobertura do relacionamento de município.
- Integrar e homologar sender/SFTP e consumidor com as regras atuais de snapshot, sigilo e integridade.
- Revisar arquitetura sob critérios permanentes do projeto antes de produção contínua, sem antecipar refatoração não bloqueante do MVP.

## 6. Prompt curto de retomada para o Codex

> Leia `docs/homologacao/sql-anywhere17-validacao-real-2026-11.md` e `docs/homologacao/sql-anywhere17-handoff-mvp.md`, além de `AGENTS.md`. Analise o estado atual do repositório e diffs locais, sem editar arquivos. Identifique como adaptar a fonte SQL Anywhere 17 (`bethadba.geempre`, `bethadba.gemunicipio`) ao extrator e contratos já existentes. Traga diagnóstico por arquivo, lacunas entre o esquema e os relatórios, plano mínimo, riscos e testes necessários. Não acesse produção, não exiba credenciais e não descarte alterações locais.

## 7. Limitações deste handoff

O conteúdo real dos módulos do repositório ainda **não foi inspecionado por esta conversa**; apenas sua listagem e status do Git foram apresentados. Qualquer afirmação sobre o comportamento interno dos módulos é hipótese até leitura pelo Codex. Os arquivos de teste executados no servidor do cliente não são presumidos versionados no computador local.
