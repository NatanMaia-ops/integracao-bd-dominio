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
       ) THEN
        SIGNAL wrong_target;
    END IF;
END;

-- Read-only and safe before or after the explicit COMMIT on the approved database.
SELECT 'companies' AS entity, COUNT(*) AS total FROM bethadba.geempre
UNION ALL SELECT 'branches', COUNT(*) FROM bethadba.fofiliais
UNION ALL SELECT 'employees', COUNT(*) FROM bethadba.foempregados
UNION ALL SELECT 'vacations', COUNT(*) FROM bethadba.FOFERIAS_AQUISITIVOS
UNION ALL SELECT 'certificates', COUNT(*) FROM bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS
UNION ALL SELECT 'absences', COUNT(*) FROM bethadba.FOAFASTAMENTOS
UNION ALL SELECT 'provisioning', COUNT(*) FROM bethadba.aud09_provisioning;

-- Project only the known synthetic rows. Compare with the independent V0 record.
SELECT codi_emp, nome_emp FROM bethadba.geempre WHERE codi_emp = 909;
SELECT codi_emp, i_filiais, nome FROM bethadba.fofiliais WHERE codi_emp = 909;
SELECT codi_emp, i_empregados, i_filiais, nome, matricula, admissao
FROM bethadba.foempregados WHERE codi_emp = 909;
SELECT codi_emp, i_empregados, i_ferias_aquisitivos, data_inicio, data_fim,
       limite_para_gozo, dias_direito, dias_gozados, dias_abono, situacao
FROM bethadba.FOFERIAS_AQUISITIVOS WHERE codi_emp = 909;
SELECT codi_emp, i_empregados, i_atestado_ocupacional, data, tipo, data_vencimento
FROM bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS WHERE codi_emp = 909;
SELECT COUNT(*) AS marker_matches FROM bethadba.aud09_provisioning
WHERE provisioning_id = LOWER(UUIDTOSTR(p1_uuid));
