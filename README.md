# Notification API + Web Admin (Python Flask, MySQL & FCM HTTP v1)

Backend API dan Web Admin untuk sistem pengiriman notifikasi kampus berbasis **Python Flask**, **MySQL**, **Firebase Authentication**, dan **Firebase Cloud Messaging (FCM HTTP v1)**.

Aplikasi ini melayani dua jenis client sekaligus:
1. **Web Admin (Browser / Postman)** — untuk mengelola user, melihat device terdaftar, mengirim notifikasi (ke 1 user, semua user, atau topic), dan memantau riwayat pengiriman.
2. **Aplikasi Mobile (Flutter)** — untuk login menggunakan Firebase Auth, mendaftarkan FCM token device, membaca kotak masuk notifikasi, dan menandai notifikasi sudah dibaca.

---

## Arsitektur & Cara Kerja Sistem

```text
┌─────────────────────────┐   fetch() + X-API-Key                  ┌──────────────────────────┐       ┌─────────────────────┐
│  Web Admin (Browser)    │ ─────────────────────────────────────► │                          │       │                     │
│  /, /users, /devices,   │                                        │   Backend Flask (app.py) │ ────► │  MySQL Database     │
│  /history               │ ◄───────────────────────────────────── │                          │ ◄──── │  (kampus_notif)     │
└─────────────────────────┘   HTML + JSON Response                 │   • Validasi & Auth      │       │  4 tabel utama      │
                                                                   │   • CRUD MySQL           │       └─────────────────────┘
┌─────────────────────────┐   HTTP + Bearer <Firebase ID Token>    │   • Kirim FCM HTTP v1    │
│  Aplikasi Flutter (HP)  │ ─────────────────────────────────────► │                          │
│  Login, Register Token, │                                        └──────────┬──────────┬────┘
│  Inbox & Read Status    │ ◄─────────────────────────────────────────────────┘          │
└───────────▲─────────────┘   JSON Response                                              │ POST messages:send
            │                                                                            ▼
            │  Push Notification (FCM)                                    ┌──────────────────────────────┐
            └──────────────────────────────────────────────────────────── │  Firebase Cloud Messaging    │
                                                                          │  (OAuth 2.0 Service Account) │
                                                                          └──────────────────────────────┘
```

### Penjelasan Diagram Arsitektur
Secara garis besar, sistem ini menggunakan arsitektur **1 Backend untuk 2 Client** yang terhubung ke **MySQL** dan **Firebase (Auth & FCM)**:

1. **Web Admin (Browser Dosen / Admin)**  
   Halaman web (`/`, `/users`, `/devices`, `/history`) yang hanya mengirim HTML kosong + JavaScript ([api.js](static/api.js)). Data diambil lewat `fetch()` ke endpoint `/api/...` dengan header `X-API-Key`.
2. **Aplikasi Flutter (HP Mahasiswa / Penerima)**  
   Aplikasi mobile yang berkomunikasi dengan endpoint `/api/me/...` menggunakan header `Authorization: Bearer <Firebase ID Token>`. Tugasnya login ke Firebase, mendaftarkan `fcm_token` HP ke server secara otomatis (tanpa salin manual), mengambil kotak masuk notifikasi, dan menandai notifikasi sudah dibaca.
3. **Backend Flask (`app.py`)**  
   Pusat logika sistem yang bertugas memverifikasi autentikasi (`X-API-Key` atau Firebase ID Token), memvalidasi input, membaca/menulis data ke MySQL, serta mengirim permintaan push notification ke FCM.
4. **MySQL Database (`kampus_notif`)**  
   Menyimpan data user, daftar device (`fcm_token`), riwayat notifikasi yang dikirim, serta kotak masuk dan status baca per penerima.
5. **Firebase Cloud Messaging (FCM HTTP v1)**  
   Layanan Google yang meneruskan push notification ke HP target. Backend melakukan autentikasi ke FCM menggunakan `service-account.json` (OAuth 2.0), lalu mengirim pesan ke endpoint `messages:send`.

### 1. Mekanisme Autentikasi (`auth.py`)
Backend memisahkan hak akses dengan dua decorator:
- **`@require_api_key` (Web Admin & Admin API `/api/...`)**  
  Setiap request wajib mengirim header `X-API-Key` yang nilainya dicocokkan dengan `ADMIN_API_KEY` di file `.env` menggunakan `hmac.compare_digest`.
- **`@require_firebase_user` (Mobile API `/api/me/...`)**  
  Aplikasi Flutter mengirim header `Authorization: Bearer <Firebase ID Token>`. Backend memverifikasi token tersebut ke Google menggunakan `id_token.verify_firebase_token()` dengan `audience` sesuai `project_id` pada `service-account.json`. Dari token yang valid, backend membaca `firebase_uid` (`sub`), `email`, `name`, dan `picture`, lalu mencocokkannya dengan tabel `users` di MySQL.

### 2. Alur Penggunaan dari Aplikasi Flutter (`routes/mobile_api.py`)
1. User login lewat **Firebase Authentication** di aplikasi Flutter hingga mendapatkan **Firebase ID Token** dan **FCM Token** device.
2. Aplikasi memanggil `POST /api/me/login` untuk mencatat/memperbarui data user ke tabel `users` di MySQL.
3. Aplikasi memanggil `POST /api/me/devices` dengan membawa `fcm_token`, `platform`, dan `device_name` agar token HP tersimpan di tabel `devices`.
4. User dapat mengambil daftar notifikasi masuk lewat `GET /api/me/notifications` serta menandai dibaca lewat `PATCH /api/me/notifications/<id>/read` atau `PATCH /api/me/notifications/read-all`.
5. Saat logout, aplikasi memanggil `DELETE /api/me/devices/<fcm_token>` agar token HP tersebut tidak lagi menerima push notification untuk akun lama.

### 3. Alur Pengiriman Notifikasi (`routes/admin_api.py` & `fcm.py`)
Ketika admin mengirim notifikasi melalui Web Admin atau `POST /api/notifications`:
1. **Validasi input**: memeriksa `target_type` (`"user"`, `"all"`, atau `"topic"`), `title`, `body`, serta opsional `image` dan `data`.
2. **Simpan ke Database (Kotak Masuk)**:
   - Menentukan daftar penerima (`user_id` tertentu jika `user`, atau seluruh user dengan `is_active = 1` jika `all`/`topic`).
   - Menyimpan metadata notifikasi ke tabel `notifications` dan membuat entri penerima di tabel `notification_recipients` (`is_read = 0`).
3. **Autentikasi OAuth 2.0 ke FCM (`fcm.py`)**:
   - Backend membaca `service-account.json` (scope `https://www.googleapis.com/auth/firebase.messaging`) untuk memperoleh OAuth 2.0 Access Token via `google-auth`.
4. **Kirim Push Notification ke FCM HTTP v1**:
   - Mengirim `POST https://fcm.googleapis.com/v1/projects/{project_id}/messages:send` dengan payload `notification`, `android` (`priority: "high"`, `channel_id: "high_importance_channel"`), serta menyertakan `notification_id` di dalam `data`.
   - Jika `target_type == "topic"`, pesan dikirim 1 kali ke topic tujuan.
   - Jika `target_type` adalah `"user"` atau `"all"`, backend melakukan iterasi ke seluruh `fcm_token` milik penerima di tabel `devices`.
5. **Evaluasi Respons & Pembersihan Token Mati**:
   - Jumlah berhasil (`sent_count`), jumlah gagal (`failed_count`), dan detail respons (`fcm_response`) disimpan kembali ke tabel `notifications`.
   - Jika FCM merespons token sudah tidak berlaku (`404`, `UNREGISTERED`, atau `not a valid FCM registration token`), baris device tersebut otomatis dihapus dari tabel `devices`.

> **Catatan Penting Konfigurasi Firebase:**  
> `service-account.json` di backend dan konfigurasi client (`google-services.json` / `GoogleService-Info.plist` / `firebase_options.dart`) pada aplikasi Flutter **harus berasal dari 1 Project Firebase yang sama**. Jika berbeda project, FCM akan menolak pengiriman dengan error `403 SENDER_ID_MISMATCH`.

---

## Struktur Database (`kampus_notif`)

Didefinisikan di [schema.sql](schema.sql) dengan 4 tabel utama:

| Tabel | Fungsi |
|---|---|
| `users` | Menyimpan profil user (`firebase_uid`, `email`, `name`, `nim`, `prodi`, `angkatan`, `phone`, `role`, `is_active`). |
| `devices` | Menyimpan `fcm_token` milik user (`user_id`, `platform`, `device_name`, `last_seen_at`). Satu user bisa memiliki lebih dari satu device. |
| `notifications` | Menyimpan riwayat notifikasi yang dikirim (`target_type`, `target`, `title`, `body`, `image_url`, `data`, `sent_count`, `failed_count`, `fcm_response`). |
| `notification_recipients` | Menyimpan kotak masuk per penerima (`notification_id`, `user_id`, `is_read`, `read_at`). |

---

## Struktur Proyek

```text
notification_api/
├── app.py                # Entry point Flask, JSONProvider ISO 8601, error handler JSON
├── auth.py               # @require_api_key (Web Admin) & @require_firebase_user (Flutter)
├── config.py             # Membaca konfigurasi dari .env & lokasi service-account.json
├── db.py                 # Koneksi MySQL (PyMySQL) + helper query_all, query_one, execute
├── fcm.py                # Pengiriman pesan ke FCM HTTP v1 menggunakan service account
├── responses.py          # Format respons JSON seragam {success, message, data}
├── routes/
│   ├── admin_api.py      # Endpoint /api/... untuk Web Admin
│   ├── mobile_api.py     # Endpoint /api/me/... untuk Aplikasi Flutter
│   ├── web.py            # Routing halaman HTML Web Admin
│   └── helpers.py        # Validasi profil & serialisasi output JSON
├── templates/            # Halaman HTML Web Admin (send, users, devices, history)
├── static/               # CSS & api.js (fetch client Web Admin)
├── schema.sql                        # DDL struktur database kampus_notif
├── seed.sql                          # Data contoh user (opsional)
├── HTTP REQ.postman_collection.json  # Export Postman praktik dasar HTTP & REST API
├── screenshots/                      # Bukti screenshot hasil pengujian
├── requirements.txt                  # Dependensi Python
├── Dockerfile                        # Image container Flask
└── docker-compose.yml                # Orchestration container MySQL + Flask API
```

---

## Cara Menjalankan

### Opsi A — Lokal (Laragon / MySQL + Python venv)

1. **Siapkan MySQL**: jalankan MySQL (misal via Laragon), lalu import `schema.sql` dan `seed.sql` (opsional):
   ```bash
   mysql -u root < schema.sql
   mysql -u root < seed.sql
   ```
2. **Konfigurasi Environment**: salin `.env.example` menjadi `.env`, lalu sesuaikan kredensial MySQL dan isi `ADMIN_API_KEY`:
   ```bash
   copy .env.example .env
   ```
3. **Siapkan Service Account Firebase**: taruh file `service-account.json` di folder `notification_api/` (atau `../notification_sender/service-account.json`, atau atur path-nya di `SERVICE_ACCOUNT_FILE` pada `.env`).
4. **Install Dependensi & Jalankan Server**:
   ```bash
   python -m venv venv
   venv\Scripts\activate          # Windows (Linux/macOS: source venv/bin/activate)
   pip install -r requirements.txt
   python app.py
   ```
5. Buka `http://localhost:5000`, masukkan **API Key** (sesuai `ADMIN_API_KEY` di `.env`) di kanan atas Web Admin, lalu klik **Simpan**.

### Opsi B — Docker Compose

1. Salin `.env.example` menjadi `.env` dan isi `ADMIN_API_KEY`:
   ```bash
   copy .env.example .env
   ```
2. Pastikan file `service-account.json` tersedia sesuai `SERVICE_ACCOUNT_PATH` di `.env` (default `../notification_sender/service-account.json`).
3. Jalankan container:
   ```bash
   docker compose up --build
   ```
   - API & Web Admin berjalan di `http://localhost:5000` (untuk emulator Android: `http://10.0.2.2:5000/api`).
   - MySQL container terekspos di port `3307` (`schema.sql` dan `seed.sql` otomatis di-import saat pertama kali dibuat).

---

## Daftar Endpoint

### Halaman Web Admin
- `GET /` — Halaman kirim notifikasi
- `GET /users` — Manajemen daftar user
- `GET /devices` — Daftar device & FCM token terdaftar
- `GET /history` — Riwayat notifikasi & status pengiriman

### API Endpoints

| Kategori | Autentikasi | Method & Endpoint | Fungsi |
|---|---|---|---|
| Umum | Tanpa Auth | `GET /api/health` | Cek status server & waktu server |
| Admin | `X-API-Key` | `GET /api/stats` | Ringkasan jumlah user, device, notifikasi, unread |
| Admin | `X-API-Key` | `GET /api/users`, `GET/PUT/DELETE /api/users/<id>` | Kelola data user |
| Admin | `X-API-Key` | `GET /api/prodi` | Daftar program studi user |
| Admin | `X-API-Key` | `GET /api/devices`, `DELETE /api/devices/<id>` | Lihat & hapus device terdaftar |
| Admin | `X-API-Key` | `GET/POST /api/notifications`, `GET /api/notifications/<id>` | Riwayat, detail penerima, dan **kirim notifikasi FCM** |
| Mobile | `Bearer <Firebase ID Token>` | `POST /api/me/login` | Sinkronisasi akun login Firebase ke MySQL |
| Mobile | `Bearer <Firebase ID Token>` | `GET/PUT /api/me` | Lihat & ubah profil sendiri |
| Mobile | `Bearer <Firebase ID Token>` | `POST /api/me/devices`, `DELETE /api/me/devices/<fcm_token>` | Daftarkan / hapus FCM token device |
| Mobile | `Bearer <Firebase ID Token>` | `GET /api/me/notifications` | Ambil kotak masuk notifikasi user |
| Mobile | `Bearer <Firebase ID Token>` | `PATCH /api/me/notifications/<id>/read`, `PATCH /api/me/notifications/read-all` | Tandai notifikasi sudah dibaca |

---

## Penjelasan Collection Postman (`HTTP REQ.postman_collection.json`)

File [HTTP REQ.postman_collection.json](HTTP%20REQ.postman_collection.json) adalah hasil export Postman Collection (schema v2.1.0, nama collection **`HTTP REQ`**) untuk **praktik dasar HTTP Request & REST API** menggunakan API publik [`https://jsonplaceholder.typicode.com`](https://jsonplaceholder.typicode.com).

Collection ini mendemonstrasikan 6 operasi dasar HTTP (CRUD & filtering) sebelum menguji backend `notification_api`:

| No | Nama Request | Method | URL | Parameter / Body | Fungsi & Penjelasan |
|---|---|---|---|---|---|
| 1 | `1. GET REQ` | `GET` | `https://jsonplaceholder.typicode.com/posts` | — | Mengambil **daftar seluruh data** `posts` (array berisi 100 object JSON) dengan status `200 OK`. |
| 2 | `2. GET 1 DATA REQ` | `GET` | `https://jsonplaceholder.typicode.com/posts/1` | Path param: `1` | Mengambil **satu data spesifik** berdasarkan ID pada path URL (`/posts/{id}`), menghasilkan 1 object JSON (`200 OK`), atau `404 Not Found` jika ID tidak ada. |
| 3 | `3. GET DATA WITH FILTER` | `GET` | `https://jsonplaceholder.typicode.com/posts?userId=1` | Query param: `userId=1` | Mengambil daftar `posts` dengan **filter query string** (`?userId=1`) sehingga hanya menampilkan postingan milik `userId: 1`. |
| 4 | `4. POST REQ` | `POST` | `https://jsonplaceholder.typicode.com/posts` | Raw JSON: `{"title": "Belajar API", "body": "Hari ini kita belajar REST API", "userId": 1}` | **Membuat data baru** dengan mengirim payload JSON pada Request Body. Server merespons `201 Created` dan mengembalikan data baru beserta `id` (simulasi `id: 101`). Bersifat *tidak idempoten* (mengirim ulang akan membuat entri baru lagi). |
| 5 | `5. PUT REQ` | `PUT` | `https://jsonplaceholder.typicode.com/posts/1` | Raw JSON: `{"title": "Belajar API CIHUY", "body": "Hari ini kita belajar REST API GENGS", "userId": 1}` | **Memperbarui/mengganti data** pada resource `/posts/1` dengan isi JSON baru. Server merespons `200 OK` dengan data hasil pembaruan. Bersifat *idempoten* (dikirim berkali-kali hasil akhirnya tetap sama). |
| 6 | `6. DELETE REQ` | `DELETE` | `https://jsonplaceholder.typicode.com/posts/1` | Raw JSON: `{}` | **Menghapus data** pada resource `/posts/1`. Server merespons `200 OK` (body `{}`). Bersifat *idempoten* (menghapus resource yang sama berulang kali tidak menggandakan efek). |

### Cara Menggunakan / Import Ulang di Postman
1. Buka aplikasi **Postman** → klik **Import**.
2. Pilih file `HTTP REQ.postman_collection.json`.
3. Buka tiap request (`1. GET REQ` sampai `6. DELETE REQ`) di sidebar **Collections → HTTP REQ**, lalu klik **Send** untuk melihat status code, header (`Content-Type: application/json`), dan response JSON masing-masing.

---

## Hasil Pengujian (Screenshot)

### 1. Pengujian Web Admin — Halaman Kirim Notifikasi
- **Halaman**: `http://localhost:5000/`
- **Hasil**: Form pengiriman notifikasi pada Web Admin digunakan untuk mengisi target (`user`, `all`, atau `topic`), judul, isi pesan, gambar, serta data tambahan sebelum dikirim ke API.

![Web Admin Kirim Notifikasi](screenshots/01-web-admin-send.png)

### 2. Bukti Request & Response Pengiriman Notifikasi (Web Admin)
- **Endpoint**: `POST /api/notifications`
- **Hasil**: Setelah tombol kirim ditekan, panel **Request** menampilkan payload JSON yang dikirim (`target_type: "user"`, `user_id: 6`), sedangkan panel **Response** menampilkan status `success: true`, pesan `"Notifikasi disimpan & dikirim"`, `recipient_count: 1`, `sent_count: 1`, `failed_count: 0`, dan `status: 200` dari FCM pada `device_id: 1`.

![Bukti Request dan Response Pengiriman Notifikasi](screenshots/02-web-admin-response.png)

### 3. Pengujian Web Admin — Daftar Device
- **Halaman**: `http://localhost:5000/devices`
- **Hasil**: Daftar device yang terdaftar dari aplikasi Flutter beserta pemilik, platform, dan potongan `fcm_token` tampil di halaman Devices.

![Web Admin Daftar Device](screenshots/03-web-admin-devices.png)

### 4. Pengujian Web Admin — Daftar / Riwayat Notifikasi
- **Halaman**: `http://localhost:5000/history`
- **Hasil**: Riwayat notifikasi yang pernah dikirim beserta jumlah penerima, status terkirim/gagal, dan jumlah sudah dibaca tampil di halaman History.

![Web Admin Daftar Notifikasi](screenshots/04-web-admin-history.png)

### 5. Pengujian Notifikasi Masuk di Aplikasi Flutter (HP)
- **Hasil**: Push notification tampil di perangkat HP penerima dan tercatat di kotak masuk aplikasi (`GET /api/me/notifications`).

![Notifikasi Masuk di HP](screenshots/05-mobile-notification.png)
