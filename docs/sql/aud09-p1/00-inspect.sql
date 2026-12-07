-- Read-only. An administrator with MONITOR must interpret the results.
SELECT PROPERTY('Name') AS server_name, DB_PROPERTY('Name') AS database_name,
       DB_PROPERTY('File') AS database_file, PROPERTY('ProductVersion') AS server_version,
       DB_PROPERTY('SnapshotIsolationState') AS snapshot_state,
       CONNECTION_PROPERTY('CommLink') AS connection_link,
       CONNECTION_PROPERTY('Number') AS own_connection, CURRENT USER AS session_user,
       dbo.sp_has_role('MONITOR') AS can_monitor;

BEGIN
    DECLARE wrong_target EXCEPTION FOR SQLSTATE '99001';
    IF COALESCE(dbo.sp_has_role('MONITOR'), 0) <> 1
       OR COALESCE(PROPERTY('Name'), '') <> 'IBD_AUD09_LAB'
       OR COALESCE(DB_PROPERTY('Name'), '') <> 'aud09_sintetico'
       OR LOWER(COALESCE(REPLACE(DB_PROPERTY('File'), CHAR(92), '/'), ''))
          <> 'c:/users/natan/appdata/local/ibd-aud09-lab/aud09_sintetico.db'
       OR UPPER(COALESCE(DB_PROPERTY('SnapshotIsolationState'), '')) <> 'ON' THEN
        SIGNAL wrong_target;
    END IF;
END;

SELECT c.Number, c.Userid, c.DBNumber, c.UncommitOps
FROM dbo.sa_conn_info() AS c
ORDER BY c.Number;

SELECT d.Number, DB_NAME(d.Number) AS loaded_database
FROM dbo.sa_db_list() AS d
ORDER BY d.Number;

SELECT u.user_name AS object_owner, t.table_name, t.table_type
FROM SYS.SYSTAB AS t
JOIN SYS.SYSUSER AS u ON u.user_id = t.creator
ORDER BY u.user_name, t.table_name;

SELECT user_name, user_type
FROM SYS.SYSUSER
WHERE LOWER(user_name) IN ('bethadba', 'aud09_reader', 'aud09_writer');
