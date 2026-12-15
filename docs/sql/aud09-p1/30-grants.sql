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

-- Both audit users must already be created through the protected UI.
BEGIN
    DECLARE wrong_provisioning EXCEPTION FOR SQLSTATE '99004';
    IF p1_uuid IS NULL
       OR (SELECT COUNT(*) FROM bethadba.aud09_provisioning) <> 1
       OR NOT EXISTS (
           SELECT 1 FROM bethadba.aud09_provisioning
           WHERE provisioning_id = LOWER(UUIDTOSTR(p1_uuid))
       )
       OR (SELECT COUNT(*) FROM SYS.SYSUSER
           WHERE LOWER(user_name) IN ('aud09_reader', 'aud09_writer')) <> 2
       OR EXISTS (
           SELECT 1 FROM SYS.SYSTABLEPERM AS p
           JOIN SYS.SYSUSER AS u ON u.user_id = p.grantee
           WHERE LOWER(u.user_name) IN ('aud09_reader', 'aud09_writer')
       )
       OR EXISTS (
           SELECT 1 FROM SYS.SYSCOLPERM AS p
           JOIN SYS.SYSUSER AS u ON u.user_id = p.grantee
           WHERE LOWER(u.user_name) IN ('aud09_reader', 'aud09_writer')
       ) THEN
        SIGNAL wrong_provisioning;
    END IF;
END;

GRANT SELECT ON bethadba.geempre TO aud09_reader;
GRANT SELECT ON bethadba.fofiliais TO aud09_reader;
GRANT SELECT ON bethadba.foempregados TO aud09_reader;
GRANT SELECT ON bethadba.FOFERIAS_AQUISITIVOS TO aud09_reader;
GRANT SELECT ON bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS TO aud09_reader;
GRANT SELECT ON bethadba.FOAFASTAMENTOS TO aud09_reader;
GRANT SELECT ON bethadba.aud09_provisioning TO aud09_reader;

GRANT SELECT ON bethadba.aud09_provisioning TO aud09_writer;
GRANT SELECT (codi_emp), UPDATE (nome_emp) ON bethadba.geempre TO aud09_writer;
GRANT SELECT (codi_emp, i_empregados), UPDATE (nome)
    ON bethadba.foempregados TO aud09_writer;
GRANT SELECT (codi_emp, i_empregados, i_ferias_aquisitivos), UPDATE (situacao, dias_gozados)
    ON bethadba.FOFERIAS_AQUISITIVOS TO aud09_writer;
GRANT SELECT (codi_emp, i_empregados, i_atestado_ocupacional), UPDATE (tipo), INSERT, DELETE
    ON bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS TO aud09_writer;
