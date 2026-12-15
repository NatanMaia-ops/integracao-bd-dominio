-- Read-only. Run after checking physical and session identity.
BEGIN
    DECLARE wrong_target EXCEPTION FOR SQLSTATE '99001';
    IF COALESCE(dbo.sp_has_role('MONITOR'), 0) <> 1
       OR COALESCE(dbo.sp_has_role('MANAGE ROLES'), 0) <> 1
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

BEGIN
    DECLARE wrong_provisioning EXCEPTION FOR SQLSTATE '99004';
    IF p1_uuid IS NULL
       OR (SELECT COUNT(*) FROM bethadba.aud09_provisioning) <> 1
       OR NOT EXISTS (
           SELECT 1 FROM bethadba.aud09_provisioning
           WHERE provisioning_id = LOWER(UUIDTOSTR(p1_uuid))
       ) THEN
        SIGNAL wrong_provisioning;
    END IF;
END;

-- Inspect each result separately. expand_down shows inherited roles/privileges.
CALL dbo.sp_displayroles('aud09_reader', 'expand_down');
CALL dbo.sp_displayroles('aud09_writer', 'expand_down');
CALL dbo.sp_displayroles('PUBLIC', 'expand_down');
CALL dbo.sp_objectpermission('aud09_reader');
CALL dbo.sp_objectpermission('aud09_writer');
CALL dbo.sp_objectpermission('PUBLIC');

-- Include every grantee on fixture objects, including roles inherited by the users.
SELECT t.table_name, u.user_name AS grantee_name,
       p.selectauth, p.insertauth, p.deleteauth, p.updateauth, p.alterauth
FROM SYS.SYSTABLEPERM AS p
JOIN SYS.SYSTAB AS t ON t.table_id = p.stable_id
JOIN SYS.SYSUSER AS u ON u.user_id = p.grantee
JOIN SYS.SYSUSER AS owner_user ON owner_user.user_id = t.creator
WHERE LOWER(owner_user.user_name) = 'bethadba'
ORDER BY t.table_name, u.user_name;

SELECT t.table_name, c.column_name, u.user_name AS grantee_name,
       p.privilege_type, p.is_grantable
FROM SYS.SYSCOLPERM AS p
JOIN SYS.SYSTAB AS t ON t.table_id = p.table_id
JOIN SYS.SYSTABCOL AS c ON c.table_id = p.table_id AND c.column_id = p.column_id
JOIN SYS.SYSUSER AS u ON u.user_id = p.grantee
JOIN SYS.SYSUSER AS owner_user ON owner_user.user_id = t.creator
WHERE LOWER(owner_user.user_name) = 'bethadba'
ORDER BY t.table_name, c.column_name, u.user_name;
