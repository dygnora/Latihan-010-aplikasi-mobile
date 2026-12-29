-- =====================================================================
--  Tabel PELACAK LARI — Materi 12 (riwayat lari tiap user)
--  Jalankan SETELAH schema.sql (database kampus_notif sudah ada).
--  Laragon: buka HeidiSQL -> File -> Run SQL file -> pilih file ini.
--  Terminal:  mysql -u root < schema_lari.sql
--  Docker  :  otomatis (04-schema_lari.sql) saat volume database masih kosong.
-- =====================================================================
USE kampus_notif;

-- ---------------------------------------------------------------------
-- 1. RUNS — satu baris = satu sesi lari yang sudah di-Simpan.
--    Angka disimpan dalam satuan dasar (meter & detik) -> mudah dihitung;
--    format "5,02 km" / "5:49 /km" dibuat di aplikasi.
--    client_id dibuat HP -> kirim ulang (sinyal putus) tidak membuat data dobel.
--    preview = +-40 titik jalur yang sudah DIRINGKAS server, untuk gambar
--    kecil di daftar Riwayat (tidak perlu memuat ribuan titik).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runs (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    user_id      INT          NOT NULL,
    client_id    VARCHAR(64)  NOT NULL,
    started_at   DATETIME     NOT NULL,            -- waktu Start (UTC)
    finished_at  DATETIME     NOT NULL,            -- waktu Finish (UTC)
    distance_m   INT          NOT NULL,            -- jarak (meter)
    duration_s   INT          NOT NULL,            -- waktu lari TANPA jeda (detik)
    avg_pace_s   INT          NULL,                -- detik per km (NULL jika jarak 0)
    start_label  VARCHAR(150) NULL,                -- contoh "Jl. Anggrek"
    splits       JSON         NOT NULL,            -- pace tiap km
    preview      JSON         NOT NULL,            -- jalur ringkas [[lat,lng],...]
    created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_runs_client (user_id, client_id),
    KEY idx_runs_user (user_id, started_at),
    CONSTRAINT fk_runs_user FOREIGN KEY (user_id)
        REFERENCES users (id) ON DELETE CASCADE
) ENGINE = InnoDB;

-- ---------------------------------------------------------------------
-- 2. RUN_POINTS — titik GPS lengkap sebuah lari (relasi one-to-many).
--    seq       = urutan titik (0, 1, 2, ...)
--    elapsed_s = detik ke-berapa (waktu lari) titik itu direkam
--    Ikut terhapus otomatis jika lari / user dihapus (ON DELETE CASCADE).
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS run_points (
    run_id     INT           NOT NULL,
    seq        INT           NOT NULL,
    lat        DECIMAL(9, 6) NOT NULL,
    lng        DECIMAL(9, 6) NOT NULL,
    elapsed_s  INT           NOT NULL,
    PRIMARY KEY (run_id, seq),
    CONSTRAINT fk_run_points_run FOREIGN KEY (run_id)
        REFERENCES runs (id) ON DELETE CASCADE
) ENGINE = InnoDB;
