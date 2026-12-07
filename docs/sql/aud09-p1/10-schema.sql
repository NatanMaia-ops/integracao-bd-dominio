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

-- An existing owner or target name is a stop, including a partial attempt.
BEGIN
    DECLARE existing_schema EXCEPTION FOR SQLSTATE '99002';
    IF EXISTS (
        SELECT 1 FROM SYS.SYSUSER
        WHERE LOWER(user_name) IN ('bethadba', 'aud09_reader', 'aud09_writer')
    ) OR EXISTS (
        SELECT 1 FROM SYS.SYSTAB
        WHERE LOWER(table_name) IN (
            'geempre', 'fofiliais', 'foempregados', 'foferias_aquisitivos',
            'foempregados_atestados_ocupacionais', 'foafastamentos',
            'aud09_provisioning'
        )
    ) THEN
        SIGNAL existing_schema;
    END IF;
END;

CREATE USER bethadba;

CREATE TABLE bethadba.geempre (
    codi_emp INTEGER NOT NULL PRIMARY KEY,
    nome_emp VARCHAR(80) NOT NULL
);

CREATE TABLE bethadba.fofiliais (
    codi_emp INTEGER NOT NULL,
    i_filiais INTEGER NOT NULL,
    nome VARCHAR(80) NOT NULL,
    PRIMARY KEY (codi_emp, i_filiais),
    FOREIGN KEY (codi_emp) REFERENCES bethadba.geempre (codi_emp)
);

CREATE TABLE bethadba.foempregados (
    codi_emp INTEGER NOT NULL,
    i_empregados INTEGER NOT NULL,
    i_filiais INTEGER NOT NULL,
    nome VARCHAR(80) NOT NULL,
    matricula VARCHAR(32) NOT NULL,
    admissao DATE NOT NULL,
    PRIMARY KEY (codi_emp, i_empregados),
    FOREIGN KEY (codi_emp, i_filiais)
        REFERENCES bethadba.fofiliais (codi_emp, i_filiais)
);

CREATE TABLE bethadba.FOFERIAS_AQUISITIVOS (
    codi_emp INTEGER NOT NULL,
    i_empregados INTEGER NOT NULL,
    i_ferias_aquisitivos INTEGER NOT NULL,
    data_inicio DATE NOT NULL,
    data_fim DATE NOT NULL,
    limite_para_gozo DATE NOT NULL,
    dias_direito DECIMAL(6,2) NOT NULL,
    dias_gozados DECIMAL(6,2) NOT NULL,
    dias_abono DECIMAL(6,2) NOT NULL,
    situacao VARCHAR(8) NOT NULL,
    PRIMARY KEY (codi_emp, i_empregados, i_ferias_aquisitivos),
    FOREIGN KEY (codi_emp, i_empregados)
        REFERENCES bethadba.foempregados (codi_emp, i_empregados)
);

CREATE TABLE bethadba.FOEMPREGADOS_ATESTADOS_OCUPACIONAIS (
    codi_emp INTEGER NOT NULL,
    i_empregados INTEGER NOT NULL,
    i_atestado_ocupacional INTEGER NOT NULL,
    data DATE NOT NULL,
    tipo VARCHAR(8) NOT NULL,
    data_vencimento DATE NOT NULL,
    PRIMARY KEY (codi_emp, i_empregados, i_atestado_ocupacional),
    FOREIGN KEY (codi_emp, i_empregados)
        REFERENCES bethadba.foempregados (codi_emp, i_empregados)
);

-- Colunas lidas pelo extrator para a situação vigente; a chave primária da
-- origem real não foi confirmada e, por isso, não é presumida aqui.
CREATE TABLE bethadba.FOAFASTAMENTOS (
    codi_emp INTEGER NOT NULL,
    i_empregados INTEGER NOT NULL,
    I_AFASTAMENTOS INTEGER NOT NULL,
    DATA_REAL DATE NOT NULL,
    DATA_FIM DATE NULL,
    FOREIGN KEY (codi_emp, i_empregados)
        REFERENCES bethadba.foempregados (codi_emp, i_empregados)
);

CREATE TABLE bethadba.aud09_provisioning (
    provisioning_id VARCHAR(36) NOT NULL PRIMARY KEY
);
