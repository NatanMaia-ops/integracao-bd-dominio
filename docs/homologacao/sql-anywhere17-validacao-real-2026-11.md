# Integração BD Domínio — Validação de acesso real ao SQL Anywhere 17

**Registro:** 26/11/2026 (consolidação do histórico recente; datas individuais dos ensaios não são confirmadas neste registro)  
**Estado:** validação inicial de conectividade, metadados e leitura controlada concluída  
**Ambiente:** servidor Windows do cliente, banco de produção — consultas autorizadas de leitura; desenvolvimento e homologação ainda pendentes  
**Não contém:** senhas, credenciais completas, host/porta/DSN de rede, documentos fiscais ou valores cadastrais.

## 1. Objetivo e limites

Documentar as descobertas comprovadas sobre o banco do Domínio, para orientar a integração ao projeto Python existente. Os testes realizados não aprovam extração irrestrita nem operação contínua em produção. A conta SQL `EXTERNO` tem privilégio de leitura para as consultas efetivamente executadas; **não foi demonstrado que ela é exclusivamente de leitura**.

## 2. Conectividade comprovada

- SGBD: SQL Anywhere 17.
- Cliente: Python 3.12 (64 bits), `pyodbc` 5.5.0, driver ODBC `SQL Anywhere 17` 64 bits.
- A configuração de destino foi lida, sem alteração, da DSN `CONTABIL` de 32 bits no Registro do Windows, obtendo `DatabaseName`, `EngineName`, e `CommLinks` (`HOST`, `ServerPort`).
- A conexão funcional é **DSN-less** para o driver 64 bits e usa `UID` e `PWD` como argumentos nomeados separados em `pyodbc.connect(...)`, em vez de embutir credenciais na string de conexão:

```python
conexao = pyodbc.connect(
    parametros,
    UID=usuario,
    PWD=senha,
    timeout=5,
    autocommit=False,
)
```

- A credencial é inserida interativamente (`getpass`), não deve ser persistida em código, logs, arquivos Markdown nem saídas do Codex.
- Resultado da sessão: `CONEXAO: OK`, `USUARIO AUTENTICADO: EXTERNO`, `SELECT CURRENT USER` aprovado e conexão encerrada.
- Arquivo funcional de referência no servidor do cliente: `teste_producao_v2_validado.py`. Este arquivo **não deve ser presumido existente no repositório local**; validar antes de utilizá-lo.
- Durante os testes, um `AttributeError` ocorreu ao tentar definir `cursor.timeout = 10`: `pyodbc.Cursor` não dispõe desse atributo. A linha foi removida; a validação então passou. Não reintroduzir esse ajuste.

## 3. Funções SQL observadas

Consulta aos metadados em `SYS.SYSROLEGRANT` e `SYS.SYSUSER` executada com `EXTERNO`:

| Concessão direta para `EXTERNO` | Observado |
| --- | --- |
| `_somenteconsulta` | Sim |
| `PUBLIC` | Sim |

Concessões observadas aos papéis:

| Origem | Papel concedido |
| --- | --- |
| `_somenteconsulta` | `PUBLIC` |
| `_somenteconsulta` | `SYS_MONITOR_ROLE` |
| `PUBLIC` | `dbo` |
| `PUBLIC` | `SYS` |
| `PUBLIC` | `SYS_MANAGE_ANY_STATISTICS_ROLE` |

**Interpretação:** são relações identificadas no catálogo, não prova de privilégios administrativos efetivos nem de ausência de `INSERT`/`UPDATE`/`DELETE`. Ainda é necessário avaliar permissões efetivas de sistema e objetos e política de acesso da integração. Nunca testar escrita em produção para descobrir permissões.

## 4. Descoberta do esquema

Proprietário de tabelas de negócio observado: `bethadba`.

### 4.1 Cadastro de empresas — `bethadba.geempre`

- Tabela física identificada no catálogo.
- Chave primária confirmada por metadados ODBC: **`codi_emp` (posição 1)**.
- `SELECT ... FROM bethadba.geempre WHERE 1=0` usando 12 campos concluiu sem erro e retornou 0 registros por desenho, validando a consulta específica e a disponibilidade dos campos.
- Amostra real subsequente: `SELECT TOP 5 ... ORDER BY codi_emp`, cinco linhas, leitura controlada, sem exibição dos valores no terminal.

Campos testados (nomes e tipos levantados do catálogo; significado inferido e sujeito a conferência):

| Campo | Tipo visto no catálogo | Interpretação provável |
| --- | --- | --- |
| `codi_emp` | integer | chave empresarial |
| `nome_emp` | char | nome cadastrado |
| `razao_emp` | varchar | razão social |
| `cgce_emp` | char | identificação fiscal |
| `ende_emp` | char | logradouro |
| `nume_emp` | integer | número |
| `bair_emp` | char | bairro |
| `cepe_emp` | char | CEP |
| `cida_emp` | char | cidade textual legada ou alternativa |
| `esta_emp` | char | UF/estado |
| `stat_emp` | char | situação cadastral (domínio não confirmado) |
| `dcad_emp` | date | data de cadastro (semântica não confirmada) |

Amostra de cinco empresas: todos os campos acima estavam preenchidos em 5/5 registros, **exceto `cida_emp`, vazio em 5/5**. Em `cgce_emp`, cinco valores continham **14 dígitos** após remoção da pontuação; isso confirma o formato observado, não valida dígitos verificadores nem titularidade de CNPJ. Nenhum valor foi exposto.

Outros campos importantes encontrados nos metadados de `geempre`: `codi_mun`, `codigo_municipio`. A inspeção de colunas foi limitada a 120; há mais colunas não enumeradas na auditoria.

### 4.2 Municípios — `bethadba.gemunicipio`

- Chave primária confirmada: **`codigo_municipio`**.
- Colunas identificadas: `nome_municipio`, `codigo_ibge`, `codigo_uf`, `codigo_estado` e outras.
- O relacionamento candidato `geempre.codigo_municipio = gemunicipio.codigo_municipio` foi verificado na mesma amostra de 5 empresas:
  - 5/5 chaves de origem preenchidas;
  - 5/5 chaves encontraram correspondência;
  - 5/5 correspondências tinham `nome_municipio` preenchido;
  - nenhuma chave retornou mais de uma correspondência no teste.
- Relação candidata para implementação inicial, **ainda não validada em toda a base nem comprovada por restrição de chave estrangeira**.

### 4.3 Município alternativo — `bethadba.efmunici`

- Chave primária confirmada: **`codi_mun`**.
- `geempre.codi_mun` veio vazio em **5/5** registros da amostra; portanto a relação candidata com `efmunici.codi_mun` não foi utilizável nesse teste. Não assumir que a coluna é sempre vazia na base inteira.

### 4.4 Outras tabelas identificadas

- `geempre_vigencia`: contém `codi_emp`, `data` e diversos campos cadastrais; função de histórico/vigência é hipótese a confirmar.
- `geempre_informacoes`: contém `codi_emp`, `setor`, `capital_aberto`, `tipo`, `origem_capital`, `esfera_poder`, `tipo_imovel`, `FRANQUIA`, `FRANQUEADORA`.
- `GEEMPPAI`: contém `codi_pai`, `codi_fil`; sugere relação matriz/filial, mas sem validação de negócio.
- `GEEMPRESAS_MODULOWEB`: contém `CODI_EMP`, `USA_DOMINIO_WEB`, `SINCRONIZAR_DADOS`.

## 5. Consulta candidata de cadastro e município

**Consulta de projeto, ainda não executada integralmente em produção**. Não executar sem limite ou plano de extração/homologação.

```sql
SELECT
    e.codi_emp,
    e.nome_emp,
    e.razao_emp,
    e.cgce_emp,
    e.ende_emp,
    e.nume_emp,
    e.bair_emp,
    e.cepe_emp,
    m.nome_municipio,
    e.esta_emp,
    e.stat_emp,
    e.dcad_emp
FROM bethadba.geempre AS e
LEFT JOIN bethadba.gemunicipio AS m
    ON e.codigo_municipio = m.codigo_municipio
```

Justificativa preliminar do `LEFT JOIN`: preservar empresas mesmo quando não houver correspondência de município; detectar e tratar faltantes no extrator. **Não** presumir que o SQL acima é contrato final. Confirmar necessidade de campos, situação cadastral, vínculo matriz/filial, periodicidade e esquema dos relatórios antes de aprovar a consulta.

## 6. Segurança e integridade

- Todos os ensaios reportados executaram **somente consultas SQL de leitura/metadados**; conexão encerrada, `rollback()` realizado pelo script.
- `autocommit=False` e `rollback()` **não convertem** uma conta com privilégios excessivos em somente leitura.
- Não registrar PII, CPF/CNPJ reais, senhas, parâmetros de conexão sensíveis nem valores completos de empresas.
- Sem operações `INSERT`, `UPDATE`, `DELETE`, DDL, alteração da DSN ou reinício de serviços do cliente.
- Confirmar privilégio de leitura para os objetos necessários, e auditoria dos privilégios efetivos antes de ativar extração contínua.
- Respeitar autorização do cliente para amostras adicionais, volume de leitura, periodicidade e acesso à produção.

## 7. O que está comprovado vs. pendente

**Comprovado:** autenticação SQL, execução de `SELECT CURRENT USER`, acesso ao catálogo, metadados de chave primária de `geempre`, `gemunicipio` e `efmunici`, consulta de projeção de 12 campos de `geempre`, amostra de cinco empresas, correspondência de município via `codigo_municipio` nessa amostra.

**Pendente:** contrato de dados do MVP; semântica de `stat_emp`, `dcad_emp` e campos cadastrais; checagem de CPF/CNPJ e normalização; metadados de FKs; testes de consistência/abrangência do join; controle de escopo por empresa; tratamento de empresas ativas/inativas; limites, paginação e retomada; perfis e privilégios efetivos; homologação com dados autorizados e validação dos relatórios; integração com sender/SFTP e backend já existentes.

## 8. Material de origem

Resultados de execução enviados na conversa durante os testes no servidor Windows do cliente. Este documento sintetiza os logs textuais e distingue observações de hipóteses. Não há anexos de dados reais neste registro.
