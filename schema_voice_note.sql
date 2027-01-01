-- =====================================================================
--  Kolom VOICE NOTE pada tabel messages (idempoten / aman dijalankan ulang)
--  Menambah msg_type, media_url, dan duration_s tanpa mengubah pesan lama.
-- =====================================================================
USE kampus_notif;

SET @col_msg_type := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = 'kampus_notif' AND TABLE_NAME = 'messages' AND COLUMN_NAME = 'msg_type'
);
SET @sql := IF(@col_msg_type = 0,
    'ALTER TABLE messages ADD COLUMN msg_type ENUM(''text'', ''audio'') NOT NULL DEFAULT ''text'' AFTER body',
    'SELECT ''kolom msg_type sudah ada'' AS info');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_media_url := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = 'kampus_notif' AND TABLE_NAME = 'messages' AND COLUMN_NAME = 'media_url'
);
SET @sql := IF(@col_media_url = 0,
    'ALTER TABLE messages ADD COLUMN media_url VARCHAR(255) NULL AFTER msg_type',
    'SELECT ''kolom media_url sudah ada'' AS info');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @col_duration_s := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = 'kampus_notif' AND TABLE_NAME = 'messages' AND COLUMN_NAME = 'duration_s'
);
SET @sql := IF(@col_duration_s = 0,
    'ALTER TABLE messages ADD COLUMN duration_s INT NULL AFTER media_url',
    'SELECT ''kolom duration_s sudah ada'' AS info');
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;
