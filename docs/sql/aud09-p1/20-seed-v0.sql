-- Execute only in reviewed Interactive SQL with -onerror exit.
BEGIN
    DECLARE wrong_target EXCEPTION FOR SQLSTATE '99001';
    IF COALESCE(dbo.sp_has_role('MONITOR'), 0) <> 1
       OR COALESCE(PROPERTY('Name'), '') <> 'IBD_AUD09_LAB'
       OR COALESCE(DB_PROPERTY('Name'), '') <> 'aud09_sintetico'
       OR LOWER(COALESCE(REPLACE(DB_PROPERTY('File'), CHAR(92), '/'), ''))
          <> 'c:/users/natan/appdata/local/ibd-aud09-lab/aud09_sintetico.db'
       OR UPPER(COALESCE(DB_PROPERTY('SnapshotIsolationState'), '')) <> 'ON'
       OR (SELECT COUNT(*) FROM dbo.sa_db_list()) <> 1
       OR EXISTS (
           SELECT 1 FROM dbo.sa_conn_info() AS c
           WHERE c.Number <> CAST(CONNECTION_PROPERTY('Number') AS INTEGER)
              OR COALESCE(c.UncommitOps, -1) <> 0
       ) THEN
        SIGNAL wrong_target;
    END IF;
END;

-- Requires connection variable p1_uuid (UNIQUEIDENTIFIER).
-- Review the uncommitted load in this session before an explicit COMMIT.
BEGIN ATOMIC
    DECLARE invalid_seed EXCEPTION FOR SQLSTATE '99003';
    DECLARE marker VARCHAR(36);
    SET marker = LOWER(UUIDTOSTR(p1_uuid));

    IF marker IS NULL
       OR SUBSTRING(marker, 15, 1) <> '4'
       OR SUBSTRING(marker, 20, 1) NOT IN ('8', '9', 'a', 'b')
       OR UPPER(COALESCE(CONNECTION_PROPERTY('chained'), '')) <> 'ON'
       OR EXISTS (SELECT 1 FROM bethadba.geempre)
       OR EXISTS (SELECT 1 FROM bethadba.fofiliais)
       OR EXISTS (SELECT 1 FROM bethadba.foempregados)
       OR EXISTS (SELECT 1 FROM bethadba.FOFERIAS_AQUISITIVOS)
       OR EXISTS (SELECT 1 FROM bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS)
       OR EXISTS (SELECT 1 FROM bethadba.aud09_provisioning) THEN
        SIGNAL invalid_seed;
    END IF;

    INSERT INTO bethadba.geempre (codi_emp, nome_emp)
    VALUES (909, 'AUD09 V0');

    INSERT INTO bethadba.fofiliais (codi_emp, i_filiais, nome)
    VALUES (909, 1, 'AUD09 FILIAL');

    INSERT INTO bethadba.foempregados
        (codi_emp, i_empregados, i_filiais, nome, matricula, admissao)
    VALUES (909, 1, 1, 'AUD09 V0', 'AUD09-1', CAST('2024-01-01' AS DATE));

    INSERT INTO bethadba.FOFERIAS_AQUISITIVOS
        (codi_emp, i_empregados, i_ferias_aquisitivos, data_inicio, data_fim,
         limite_para_gozo, dias_direito, dias_gozados, dias_abono, situacao)
    VALUES (909, 1, 1, CAST('2024-01-01' AS DATE), CAST('2024-12-31' AS DATE),
            CAST('2025-12-31' AS DATE), 30.00, 0.00, 0.00, 'V0');

    INSERT INTO bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS
        (codi_emp, i_empregados, i_atestado_ocupacional, data, tipo, data_vencimento)
    VALUES (909, 1, 1, CAST('2025-01-01' AS DATE), 'V0', CAST('2026-01-01' AS DATE));

    INSERT INTO bethadba.aud09_provisioning (provisioning_id) VALUES (marker);
END;
