"""[Materi 10] Kirim push FCM ke SEMUA device milik beberapa user.

Dipakai oleh fitur chat:
  - pesan baru  → notifikasi biasa (muncul di HP) + data {type: "chat", ...}
  - pesan dibaca → data-only {type: "chat_read", ...} (tidak muncul, hanya mencolek app)

Pesan chat sudah TERSIMPAN di MySQL sebelum fungsi ini dipanggil.
Jadi kalau push gagal (HP mati, internet putus), pesan tidak hilang:
aplikasi tetap mendapatkannya saat mengambil data dari API.
"""
import fcm
from db import execute, query_all


def push_to_users(user_ids: list[int], data: dict, title: str = "", body: str = "",
                  tag: str | None = None, data_only: bool = False) -> dict:
    """Mengembalikan ringkasan: {"devices": n, "sent": n, "failed": n}."""
    summary = {"devices": 0, "sent": 0, "failed": 0}
    if not user_ids:
        return summary

    placeholders = ", ".join(["%s"] * len(user_ids))
    devices = query_all(
        f"SELECT id, fcm_token FROM devices WHERE user_id IN ({placeholders})", user_ids
    )
    summary["devices"] = len(devices)

    for dev in devices:
        if data_only:
            message = fcm.build_data_message(dev["fcm_token"], data)
        else:
            message = fcm.build_message("token", dev["fcm_token"], title, body, data=data, tag=tag)
        try:
            status, resp = fcm.send(message)
        except Exception as e:  # service account tidak ada, internet putus, dll.
            print(f"[PUSH] Gagal mengirim ke device {dev['id']}: {e}")
            summary["failed"] += 1
            continue

        if status == 200:
            summary["sent"] += 1
        else:
            summary["failed"] += 1
            if fcm.is_token_dead(status, resp):
                execute("DELETE FROM devices WHERE id = %s", (dev["id"],))
    return summary
