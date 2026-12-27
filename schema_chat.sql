-- =====================================================================
--  Tabel CHAT — Materi 10 (chat seperti WhatsApp)
--  Jalankan SETELAH schema.sql (database kampus_notif sudah ada).
--  Laragon: buka HeidiSQL → File → Run SQL file → pilih file ini.
--  Terminal:  mysql -u root < schema_chat.sql
-- =====================================================================
USE kampus_notif;

-- ---------------------------------------------------------------------
-- 1. CONVERSATIONS — satu "ruang chat".
--    private = chat 1 lawan 1, group = grup (untuk latihan pengayaan).
--    private_key = "idKecil-idBesar" (contoh "3-7") → UNIQUE, sehingga
--    sepasang user hanya punya SATU ruang chat private.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversations (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    type         ENUM('private', 'group') NOT NULL DEFAULT 'private',
    title        VARCHAR(100) NULL,             -- nama grup (NULL untuk private)
    private_key  VARCHAR(50)  NULL UNIQUE,      -- hanya untuk private
    created_by   INT          NULL,
    created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_conversations_creator FOREIGN KEY (created_by)
        REFERENCES users (id) ON DELETE SET NULL
) ENGINE = InnoDB;

-- ---------------------------------------------------------------------
-- 2. CONVERSATION_MEMBERS — siapa saja anggota sebuah ruang chat,
--    dan sampai pesan mana ia sudah MENERIMA (delivered) & MEMBACA (read).
--    Cukup simpan ID pesan terakhir → tidak perlu satu baris per pesan.
--    Inilah sumber centang ✓✓ abu-abu dan ✓✓ biru.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversation_members (
    id                         INT AUTO_INCREMENT PRIMARY KEY,
    conversation_id            INT      NOT NULL,
    user_id                    INT      NOT NULL,
    last_delivered_message_id  INT      NOT NULL DEFAULT 0,
    last_read_message_id       INT      NOT NULL DEFAULT 0,
    joined_at                  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_member (conversation_id, user_id),
    KEY idx_member_user (user_id),
    CONSTRAINT fk_members_conversation FOREIGN KEY (conversation_id)
        REFERENCES conversations (id) ON DELETE CASCADE,
    CONSTRAINT fk_members_user FOREIGN KEY (user_id)
        REFERENCES users (id) ON DELETE CASCADE
) ENGINE = InnoDB;

-- ---------------------------------------------------------------------
-- 3. MESSAGES — isi percakapan.
--    client_id = ID buatan aplikasi untuk setiap pesan. Jika aplikasi
--    mengirim ULANG pesan yang sama (sinyal putus), server mengenalinya
--    lewat UNIQUE (sender_id, client_id) sehingga pesan tidak dobel.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS messages (
    id               INT AUTO_INCREMENT PRIMARY KEY,
    conversation_id  INT          NOT NULL,
    sender_id        INT          NOT NULL,
    body             TEXT         NOT NULL,
    client_id        VARCHAR(64)  NULL,
    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_message_client (sender_id, client_id),
    KEY idx_messages_conversation (conversation_id, id),
    CONSTRAINT fk_messages_conversation FOREIGN KEY (conversation_id)
        REFERENCES conversations (id) ON DELETE CASCADE,
    CONSTRAINT fk_messages_sender FOREIGN KEY (sender_id)
        REFERENCES users (id) ON DELETE CASCADE
) ENGINE = InnoDB;

-- ---------------------------------------------------------------------
-- 4. STATUS ONLINE — kolom users.last_seen_at
--    Diperbarui backend setiap kali aplikasi memanggil API (maks. 1x / 30 detik).
--    "Online" = aktif dalam 60 detik terakhir; selain itu "terakhir dilihat ...".
--    MySQL tidak punya "ADD COLUMN IF NOT EXISTS", jadi dicek dulu lewat
--    information_schema agar file ini AMAN dijalankan berulang kali.
-- ---------------------------------------------------------------------
SET @ada_kolom := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = 'kampus_notif' AND TABLE_NAME = 'users' AND COLUMN_NAME = 'last_seen_at'
);
SET @sql := IF(@ada_kolom = 0,
    'ALTER TABLE users ADD COLUMN last_seen_at DATETIME NULL AFTER last_login_at',
    'SELECT ''kolom last_seen_at sudah ada'' AS info');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
