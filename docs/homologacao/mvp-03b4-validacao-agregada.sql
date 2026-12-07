-- MVP-03B.4: roteiro para Interactive SQL / SQL Anywhere 17.
-- PREPARADO, NAO EXECUTADO pelo agente. Somente SELECT; sem objetos temporarios.
-- Executar manualmente apenas na copia local autorizada homologacao-m32,
-- servidor IBD_M32_LAB, banco contabil_atual, apos conferir identidade A0
-- e autorizacao vigente. Nao usar producao, nao fornecer credenciais neste arquivo.
-- Conferir no perfil ja aprovado: SharedMemory, ASTART=NO, sem destino remoto.
-- Nao habilitar SNAPSHOT nem alterar opcoes para executar este roteiro.
-- Usar sessao autorizada consistente e copia sem alteracoes concorrentes;
-- se nao houver garantia de mesma visao, comparacao = INCONCLUSIVA.
-- Executar cada SELECT separadamente. Erro ou divergencia: parar, preservar
-- apenas agregados e mensagem sanitizada; sem repeticao automatica ou correcao.
-- Nao retornar/exportar linhas individuais, nomes, documentos ou matriculas.
--
-- 1. Reproduz as subconsultas e os JOINs de list_employees(reference_date=...).
-- Escopo: todas as empresas visiveis, como na chamada sem filtros opcionais.
-- Data fixa nas quatro posicoes; nao depende de CURRENT DATE.
-- COUNT diferente de 1 impede interpretar MIN, mesmo com codigos repetidos.
-- CASE distingue ferias; no JSON v1 ferias continuam desconhecida.
-- Esperado: total=275, trabalhando=140, desligados=134, afastados=1,
-- licenca_maternidade=1, ferias=0, sem_vigencia=0, multiplas=0,
-- codigo_desconhecido=0. Os totais nao homologam semantica funcional.
WITH situacoes AS (
    SELECT emp.codi_emp, emp.i_empregados,
        (SELECT COUNT(*) FROM bethadba.FOAFASTAMENTOS af
         WHERE af.codi_emp = emp.codi_emp AND af.i_empregados = emp.i_empregados
           AND af.DATA_REAL <= CAST('2026-11-23' AS DATE)
           AND (af.DATA_FIM IS NULL OR af.DATA_FIM >= CAST('2026-11-23' AS DATE))) AS n,
        (SELECT MIN(af.I_AFASTAMENTOS) FROM bethadba.FOAFASTAMENTOS af
         WHERE af.codi_emp = emp.codi_emp AND af.i_empregados = emp.i_empregados
           AND af.DATA_REAL <= CAST('2026-11-23' AS DATE)
           AND (af.DATA_FIM IS NULL OR af.DATA_FIM >= CAST('2026-11-23' AS DATE))) AS codigo
    FROM bethadba.foempregados emp
    JOIN bethadba.fofiliais filial
      ON emp.codi_emp = filial.codi_emp AND emp.i_filiais = filial.i_filiais
    JOIN bethadba.geempre empresa ON filial.codi_emp = empresa.codi_emp
)
SELECT COUNT(*) AS total,
    COALESCE(SUM(CASE WHEN n = 1 AND codigo = 1 THEN 1 ELSE 0 END), 0) AS trabalhando,
    COALESCE(SUM(CASE WHEN n = 1 AND codigo = 8 THEN 1 ELSE 0 END), 0) AS desligados,
    COALESCE(SUM(CASE WHEN n = 1 AND codigo IN (5,6,7,18,32,59) THEN 1 ELSE 0 END), 0) AS afastados,
    COALESCE(SUM(CASE WHEN n = 1 AND codigo = 5 THEN 1 ELSE 0 END), 0) AS licenca_maternidade,
    COALESCE(SUM(CASE WHEN n = 1 AND codigo = 9 THEN 1 ELSE 0 END), 0) AS ferias,
    COALESCE(SUM(CASE WHEN n = 0 THEN 1 ELSE 0 END), 0) AS sem_vigencia,
    COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS multiplas,
    COALESCE(SUM(CASE WHEN n = 1 AND
        (codigo IS NULL OR codigo NOT IN (1,8,9,5,6,7,18,32,59))
        THEN 1 ELSE 0 END), 0) AS codigo_desconhecido
FROM situacoes;

-- 2. Detecta perdas/multiplicacao nos JOINs, inclusive quando totais se compensam.
-- Esperado: empregados=275, vinculos_duplicados=0, sem_correspondencia=0,
-- multiplas_correspondencias=0. Nenhum identificador e retornado.
WITH por_empregado AS (
    SELECT emp.codi_emp, emp.i_empregados,
        (SELECT COUNT(*) FROM bethadba.fofiliais filial
         JOIN bethadba.geempre empresa ON filial.codi_emp = empresa.codi_emp
         WHERE filial.codi_emp = emp.codi_emp AND filial.i_filiais = emp.i_filiais) AS n
    FROM bethadba.foempregados emp
), duplicados AS (
    SELECT codi_emp, i_empregados
    FROM bethadba.foempregados
    GROUP BY codi_emp, i_empregados HAVING COUNT(*) > 1
)
SELECT COUNT(*) AS empregados,
    (SELECT COUNT(*) FROM duplicados) AS vinculos_duplicados,
    COALESCE(SUM(CASE WHEN n = 0 THEN 1 ELSE 0 END), 0) AS sem_correspondencia,
    COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS multiplas_correspondencias
FROM por_empregado;

-- 3. Sinal de ambiguidade de COMPANY_ID por vinculo, sem revelar seu valor.
-- Inclui nulo como variante. Reproduz apenas o universo de empregados visiveis.
-- Mais de uma variante exige reconciliacao antes de homologar a consulta.
-- Zero casos nao prova que COMPANY_ID seja dispensavel nem autoriza associar
-- COMPANY_ID a codi_emp ou a uma coluna ainda nao comprovada de foempregados.
-- O catalogo FOAFASTAMENTOS_TIPOS nao e unido pela implementacao.
WITH variantes AS (
    SELECT af.codi_emp, af.i_empregados,
        COUNT(DISTINCT af.COMPANY_ID)
          + CASE WHEN COUNT(*) > COUNT(af.COMPANY_ID) THEN 1 ELSE 0 END AS n
    FROM bethadba.FOAFASTAMENTOS af
    WHERE EXISTS (SELECT 1 FROM bethadba.foempregados emp
        WHERE emp.codi_emp = af.codi_emp AND emp.i_empregados = af.i_empregados)
    GROUP BY af.codi_emp, af.i_empregados
)
SELECT COUNT(*) AS vinculos_com_historico,
    COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS company_id_ambiguo
FROM variantes;

-- ACEITE:
-- PASS da comparacao agregada: resultados 1 e 2 coincidem integralmente,
-- mesma referencia/visao/escopo e execucao nativa sem erro; comparar tambem
-- com relatorios oficiais do Dominio, sem compartilhar registros pessoais.
-- NO-GO: divergencias, duplicidades, falta de identidade ou escopo nao aprovado.
-- INCONCLUSIVO: erro, cancelamento, mudancas concorrentes ou prova insuficiente.
-- COMPANY_ID: exigir confirmacao administrativa/funcional da chave de tenant
-- e de seu relacionamento antes do aceite integral. Este roteiro nao o presume.
-- Nenhuma soma coincidente substitui essa confirmacao ou homologa producao.
