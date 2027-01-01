"""[Materi 10] API CHAT untuk aplikasi Flutter (seperti WhatsApp).

Semua endpoint wajib header:  Authorization: Bearer <Firebase ID Token>

| Method | Endpoint                                  | Fungsi                                 |
|--------|-------------------------------------------|----------------------------------------|
| GET    | /api/me/contacts?search=                  | daftar user yang bisa diajak chat      |
| GET    | /api/me/chats                             | daftar percakapan saya (+ belum dibaca)|
| POST   | /api/me/chats                             | buka / buat chat dengan user lain      |
| GET    | /api/me/chats/<id>/messages               | ambil pesan (?after_id= / ?before_id=) |
| POST   | /api/me/chats/<id>/messages               | kirim pesan                            |
| PATCH  | /api/me/chats/<id>/read                   | tandai sudah dibaca (centang biru)     |

Cara kerja "real-time":
  1. Pesan disimpan ke MySQL (sumber kebenaran).
  2. Server mengirim push FCM ke HP penerima → aplikasi langsung mengambil pesan baru.
  3. Aplikasi juga mengecek berkala (polling) sebagai cadangan jika push terlambat.

Status "Online": setiap request aplikasi memperbarui users.last_seen_at
(lihat touch_last_seen). Online = aktif dalam ONLINE_SECONDS terakhir.
"""
from datetime import datetime

from flask import Blueprint, g, request
from pymysql.err import IntegrityError

from auth import require_firebase_user
from db import execute, query_all, query_one
from push import push_to_users
from responses import error, ok

bp = Blueprint("chat_api", __name__, url_prefix="/api/me")

MAX_BODY = 2000          # panjang maksimal satu pesan
DEFAULT_LIMIT = 30       # jumlah pesan per halaman
CONTACT_FIELDS = "id, name, email, nim, prodi, role, photo_url"
ONLINE_SECONDS = 60      # dianggap "Online" jika aktif dalam 60 detik terakhir
TOUCH_SECONDS = 30       # last_seen_at diperbarui paling sering 1x per 30 detik


def _presence(alias: str = "") -> str:
    """Kolom status online. Dihitung di MySQL (jam server), bukan di HP,
    karena jam HP bisa berbeda dengan jam server."""
    a = f"{alias}." if alias else ""
    return (
        f"{a}last_seen_at, ({a}last_seen_at IS NOT NULL AND "
        f"{a}last_seen_at >= NOW() - INTERVAL {ONLINE_SECONDS} SECOND) AS is_online"
    )


# ================================================================
#  Status online: dicatat otomatis setelah SETIAP request aplikasi
# ================================================================
@bp.after_app_request
def touch_last_seen(response):
    """Berlaku untuk semua endpoint yang memakai @require_firebase_user (g.user terisi),
    termasuk /api/me/... dari materi 9 — jadi file auth.py tidak perlu diubah."""
    user = g.get("user")
    if user and response.status_code < 400:
        last = user.get("last_seen_at")
        if last is None or (datetime.now() - last).total_seconds() > TOUCH_SECONDS:
            try:
                execute("UPDATE users SET last_seen_at = NOW() WHERE id = %s", (user["id"],))
            except Exception as e:  # kolom belum ada (schema_chat.sql bagian 4 belum dijalankan)
                print(f"[CHAT] Gagal memperbarui last_seen_at: {e}")
    return response


# ================================================================
#  Fungsi bantu
# ================================================================
def _need_login_first():
    return error("User belum terdaftar. Panggil POST /api/me/login terlebih dahulu.", 404)


def _membership(chat_id: int) -> dict | None:
    """Baris conversation_members milik user yang login (None = bukan anggota)."""
    return query_one(
        "SELECT * FROM conversation_members WHERE conversation_id = %s AND user_id = %s",
        (chat_id, g.user["id"]),
    )


def _others_progress(chat_id: int) -> tuple[int, int]:
    """Sampai pesan mana SEMUA anggota lain sudah menerima & membaca.
    Untuk chat private hanya ada 1 anggota lain. Untuk grup dipakai MIN
    (centang biru jika semua anggota sudah membaca)."""
    row = query_one(
        "SELECT MIN(last_delivered_message_id) AS delivered, MIN(last_read_message_id) AS read_id "
        "FROM conversation_members WHERE conversation_id = %s AND user_id <> %s",
        (chat_id, g.user["id"]),
    )
    return int(row["delivered"] or 0), int(row["read_id"] or 0)


def _mark_delivered(chat_ids: list[int] | None = None):
    """Saat aplikasi mengambil data, berarti pesan sudah SAMPAI di HP → centang dua."""
    sql = (
        "UPDATE conversation_members cm SET cm.last_delivered_message_id = GREATEST("
        "  cm.last_delivered_message_id,"
        "  (SELECT COALESCE(MAX(m.id), 0) FROM messages m WHERE m.conversation_id = cm.conversation_id)"
        ") WHERE cm.user_id = %s"
    )
    params = [g.user["id"]]
    if chat_ids:
        sql += f" AND cm.conversation_id IN ({', '.join(['%s'] * len(chat_ids))})"
        params += chat_ids
    execute(sql, params)


def _clean_person(row: dict, with_phone: bool = False) -> dict:
    """Data user untuk aplikasi chat (+ status online)."""
    keys = ["id", "name", "email", "nim", "prodi", "role", "photo_url", "last_seen_at"]
    if with_phone:
        keys.append("phone")  # hanya untuk lawan bicara, tidak di daftar kontak
    person = {k: row.get(k) for k in keys}
    person["is_online"] = bool(row.get("is_online"))
    return person


def _peer_of(chat_id: int) -> dict | None:
    """Lawan bicara di chat PRIVATE (None untuk grup)."""
    row = query_one(
        f"SELECT u.{CONTACT_FIELDS.replace(', ', ', u.')}, u.phone, {_presence('u')} "
        "FROM conversation_members cm JOIN users u ON u.id = cm.user_id "
        "JOIN conversations c ON c.id = cm.conversation_id "
        "WHERE cm.conversation_id = %s AND cm.user_id <> %s AND c.type = 'private'",
        (chat_id, g.user["id"]),
    )
    return _clean_person(row, with_phone=True) if row else None


def _clean_message(row: dict) -> dict:
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "sender_id": row["sender_id"],
        "sender_name": row.get("sender_name"),
        "body": row["body"],
        "client_id": row["client_id"],
        "created_at": row["created_at"],
        "is_mine": row["sender_id"] == g.user["id"],
    }


MESSAGE_SELECT = (
    "SELECT m.id, m.conversation_id, m.sender_id, m.body, m.client_id, m.created_at, "
    "COALESCE(u.name, u.email) AS sender_name "
    "FROM messages m JOIN users u ON u.id = m.sender_id "
)


def _load_chats(chat_id: int | None = None, only_with_messages: bool = True) -> list[dict]:
    """Daftar percakapan user yang login, lengkap dengan lawan bicara,
    pesan terakhir, jumlah belum dibaca, dan progres baca anggota lain."""
    where = "me.user_id = %s"
    params: list = [g.user["id"]]
    if chat_id is not None:
        where += " AND c.id = %s"
        params.append(chat_id)
    if only_with_messages:
        where += " AND m.id IS NOT NULL"  # chat kosong tidak ditampilkan (seperti WhatsApp)

    rows = query_all(
        "SELECT c.id, c.type, c.title, c.created_at, "
        "       m.id AS last_id, m.sender_id AS last_sender_id, m.body AS last_body, "
        "       m.client_id AS last_client_id, m.created_at AS last_created_at, "
        "       (SELECT COUNT(*) FROM messages x WHERE x.conversation_id = c.id "
        "        AND x.id > me.last_read_message_id AND x.sender_id <> me.user_id) AS unread_count "
        "FROM conversation_members me "
        "JOIN conversations c ON c.id = me.conversation_id "
        "LEFT JOIN messages m ON m.id = (SELECT MAX(id) FROM messages WHERE conversation_id = c.id) "
        f"WHERE {where} "
        "ORDER BY COALESCE(m.created_at, c.created_at) DESC, c.id DESC",
        params,
    )
    if not rows:
        return []

    # Anggota LAIN dari semua percakapan di atas — cukup satu query
    ids = [r["id"] for r in rows]
    members = query_all(
        "SELECT cm.conversation_id, cm.last_delivered_message_id, cm.last_read_message_id, "
        f"      u.{CONTACT_FIELDS.replace(', ', ', u.')}, u.phone, {_presence('u')} "
        "FROM conversation_members cm JOIN users u ON u.id = cm.user_id "
        f"WHERE cm.conversation_id IN ({', '.join(['%s'] * len(ids))}) AND cm.user_id <> %s",
        [*ids, g.user["id"]],
    )
    by_chat: dict[int, list[dict]] = {}
    for mem in members:
        by_chat.setdefault(mem["conversation_id"], []).append(mem)

    result = []
    for r in rows:
        others = by_chat.get(r["id"], [])
        peer = None
        if r["type"] == "private" and others:
            peer = _clean_person(others[0], with_phone=True)
        title = r["title"] or (peer and (peer["name"] or peer["email"])) or "Chat"
        last_message = None
        if r["last_id"]:
            last_message = {
                "id": r["last_id"],
                "conversation_id": r["id"],
                "sender_id": r["last_sender_id"],
                "body": r["last_body"],
                "client_id": r["last_client_id"],
                "created_at": r["last_created_at"],
                "is_mine": r["last_sender_id"] == g.user["id"],
            }
        result.append({
            "id": r["id"],
            "type": r["type"],
            "title": title,
            "peer": peer,
            "member_count": len(others) + 1,
            "last_message": last_message,
            "unread_count": int(r["unread_count"]),
            "delivered_up_to": min((o["last_delivered_message_id"] for o in others), default=0),
            "read_up_to": min((o["last_read_message_id"] for o in others), default=0),
        })
    return result


# ================================================================
#  1. KONTAK
# ================================================================
@bp.get("/contacts")
@require_firebase_user
def contacts():
    """Semua user aktif selain diri sendiri. ?search= mencari nama / email / NIM."""
    if g.user is None:
        return _need_login_first()
    search = request.args.get("search", "").strip()
    sql = f"SELECT {CONTACT_FIELDS}, {_presence()} FROM users WHERE is_active = 1 AND id <> %s"
    params: list = [g.user["id"]]
    if search:
        sql += " AND (name LIKE %s OR email LIKE %s OR nim LIKE %s)"
        like = f"%{search}%"
        params += [like, like, like]
    sql += " ORDER BY COALESCE(name, email) LIMIT 50"
    return ok([_clean_person(r) for r in query_all(sql, params)])


# ================================================================
#  2. DAFTAR PERCAKAPAN
# ================================================================
@bp.get("/chats")
@require_firebase_user
def list_chats():
    if g.user is None:
        return _need_login_first()
    _mark_delivered()  # semua pesan yang terlihat di daftar → sudah sampai
    chats = _load_chats()
    total_unread = sum(c["unread_count"] for c in chats)
    return ok(chats, total_unread=total_unread)


@bp.post("/chats")
@require_firebase_user
def open_chat():
    """Body: {"user_id": 7}. Membuka chat private dengan user 7.
    Jika sudah pernah ada → 200 (chat lama), jika belum → 201 (chat baru)."""
    if g.user is None:
        return _need_login_first()
    body = request.get_json(silent=True) or {}
    other_id = body.get("user_id")
    if not isinstance(other_id, int):
        return error("Data tidak valid", 422, {"user_id": "Wajib angka (id user)"})
    if other_id == g.user["id"]:
        return error("Data tidak valid", 422, {"user_id": "Tidak bisa chat dengan diri sendiri"})
    other = query_one("SELECT id FROM users WHERE id = %s AND is_active = 1", (other_id,))
    if other is None:
        return error("User tujuan tidak ditemukan", 404)

    a, b = sorted([g.user["id"], other_id])
    key = f"{a}-{b}"
    existing = query_one("SELECT id FROM conversations WHERE private_key = %s", (key,))
    status, message = 200, "Chat sudah ada"
    if existing:
        chat_id = existing["id"]
    else:
        try:
            chat_id = execute(
                "INSERT INTO conversations (type, private_key, created_by) VALUES ('private', %s, %s)",
                (key, g.user["id"]),
            )
            execute(
                "INSERT INTO conversation_members (conversation_id, user_id) VALUES (%s, %s), (%s, %s)",
                (chat_id, a, chat_id, b),
            )
            status, message = 201, "Chat baru dibuat"
        except IntegrityError:
            # Dua orang membuka chat bersamaan → pakai yang sudah dibuat duluan
            chat_id = query_one("SELECT id FROM conversations WHERE private_key = %s", (key,))["id"]

    chat = _load_chats(chat_id, only_with_messages=False)[0]
    return ok(chat, message, status)


# ================================================================
#  3. PESAN
# ================================================================
@bp.get("/chats/<int:chat_id>/messages")
@require_firebase_user
def get_messages(chat_id):
    """Query parameter (pilih salah satu):
      (kosong)     → pesan TERBARU (saat ruang chat dibuka)
      ?after_id=120 → pesan SETELAH id 120 (pesan baru, dipakai polling)
      ?before_id=80 → pesan SEBELUM id 80 (scroll ke atas, pesan lama)
      ?limit=30     → jumlah maksimal (default 30, maks 100)
    """
    if g.user is None:
        return _need_login_first()
    if _membership(chat_id) is None:
        return error("Chat tidak ditemukan", 404)

    limit = min(max(request.args.get("limit", DEFAULT_LIMIT, type=int), 1), 100)
    after_id = request.args.get("after_id", type=int)
    before_id = request.args.get("before_id", type=int)

    if after_id is not None:
        rows = query_all(
            MESSAGE_SELECT + "WHERE m.conversation_id = %s AND m.id > %s ORDER BY m.id ASC LIMIT %s",
            (chat_id, after_id, limit),
        )
    else:
        sql = MESSAGE_SELECT + "WHERE m.conversation_id = %s"
        params: list = [chat_id]
        if before_id is not None:
            sql += " AND m.id < %s"
            params.append(before_id)
        sql += " ORDER BY m.id DESC LIMIT %s"
        params.append(limit)
        rows = list(reversed(query_all(sql, params)))  # tampilkan urut lama → baru

    has_more = after_id is None and len(rows) == limit
    _mark_delivered([chat_id])
    delivered, read_id = _others_progress(chat_id)
    return ok(
        [_clean_message(r) for r in rows],
        delivered_up_to=delivered,
        read_up_to=read_id,
        has_more=has_more,
        peer=_peer_of(chat_id),  # nama, HP, status online → AppBar ruang chat
    )


@bp.post("/chats/<int:chat_id>/messages")
@require_firebase_user
def send_message(chat_id):
    """Body: {"body": "Halo!", "client_id": "a1b2c3"} (client_id opsional)."""
    if g.user is None:
        return _need_login_first()
    if _membership(chat_id) is None:
        return error("Chat tidak ditemukan", 404)

    data = request.get_json(silent=True) or {}
    text = str(data.get("body", "")).strip()
    client_id = str(data.get("client_id") or "").strip()[:64] or None
    if not text:
        return error("Data tidak valid", 422, {"body": "Pesan tidak boleh kosong"})
    if len(text) > MAX_BODY:
        return error("Data tidak valid", 422, {"body": f"Maksimal {MAX_BODY} karakter"})

    # Pesan yang sama dikirim ulang (retry) → kembalikan yang lama, jangan dobel
    if client_id:
        dup = query_one(
            MESSAGE_SELECT + "WHERE m.sender_id = %s AND m.client_id = %s",
            (g.user["id"], client_id),
        )
        if dup:
            return ok(_clean_message(dup), "Pesan sudah pernah diterima")

    try:
        message_id = execute(
            "INSERT INTO messages (conversation_id, sender_id, body, client_id) VALUES (%s, %s, %s, %s)",
            (chat_id, g.user["id"], text, client_id),
        )
    except IntegrityError:
        dup = query_one(
            MESSAGE_SELECT + "WHERE m.sender_id = %s AND m.client_id = %s",
            (g.user["id"], client_id),
        )
        return ok(_clean_message(dup), "Pesan sudah pernah diterima")

    # Pesan sendiri otomatis dianggap sudah dibaca oleh pengirimnya
    execute(
        "UPDATE conversation_members SET last_read_message_id = %s, last_delivered_message_id = %s "
        "WHERE conversation_id = %s AND user_id = %s",
        (message_id, message_id, chat_id, g.user["id"]),
    )
    message = _clean_message(query_one(MESSAGE_SELECT + "WHERE m.id = %s", (message_id,)))

    # Push ke HP semua anggota lain
    chat = query_one("SELECT type, title FROM conversations WHERE id = %s", (chat_id,))
    receivers = [
        r["user_id"]
        for r in query_all(
            "SELECT user_id FROM conversation_members WHERE conversation_id = %s AND user_id <> %s",
            (chat_id, g.user["id"]),
        )
    ]
    sender_name = message["sender_name"]
    title = sender_name if chat["type"] == "private" else f"{chat['title']}: {sender_name}"
    push_body = "🖼️ Mengirim stiker" if text.startswith("[sticker:") and text.endswith("]") else text[:100]
    summary = push_to_users(
        receivers,
        data={
            "type": "chat",
            "chat_id": chat_id,
            "message_id": message_id,
            "sender_id": g.user["id"],
            "sender_name": sender_name,
            "chat_title": chat["title"] or sender_name,
        },
        title=title,
        body=push_body,
        tag=f"chat_{chat_id}",  # notifikasi dari chat yang sama saling menggantikan
    )
    return ok(message, "Pesan terkirim", 201, push=summary)


@bp.patch("/chats/<int:chat_id>/read")
@require_firebase_user
def mark_chat_read(chat_id):
    """Tandai semua pesan di chat ini sudah dibaca (atau sampai last_message_id)."""
    if g.user is None:
        return _need_login_first()
    member = _membership(chat_id)
    if member is None:
        return error("Chat tidak ditemukan", 404)

    body = request.get_json(silent=True) or {}
    max_id = int(
        query_one(
            "SELECT COALESCE(MAX(id), 0) AS max_id FROM messages WHERE conversation_id = %s",
            (chat_id,),
        )["max_id"]
    )
    last_id = body.get("last_message_id")
    # Tidak dikirim → baca semua. Dikirim → tidak boleh melebihi pesan terakhir yang ada.
    last_id = min(last_id, max_id) if isinstance(last_id, int) else max_id

    new_read = max(member["last_read_message_id"], last_id)
    if new_read > member["last_read_message_id"]:
        execute(
            "UPDATE conversation_members SET last_read_message_id = %s, "
            "last_delivered_message_id = GREATEST(last_delivered_message_id, %s) WHERE id = %s",
            (new_read, new_read, member["id"]),
        )
        # Beri tahu pengirim agar centangnya berubah biru (push data-only, tidak muncul di HP)
        others = [
            r["user_id"]
            for r in query_all(
                "SELECT user_id FROM conversation_members WHERE conversation_id = %s AND user_id <> %s",
                (chat_id, g.user["id"]),
            )
        ]
        push_to_users(
            others,
            data={
                "type": "chat_read",
                "chat_id": chat_id,
                "reader_id": g.user["id"],
                "last_read_message_id": new_read,
            },
            data_only=True,
        )
    return ok({"chat_id": chat_id, "last_read_message_id": new_read}, "Ditandai sudah dibaca")
