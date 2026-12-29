"""[Materi 12] API PELACAK LARI — riwayat lari tiap user.

Aplikasi Flutter (header  Authorization: Bearer <Firebase ID Token>):

| Method | Endpoint                 | Fungsi                                        |
|--------|--------------------------|-----------------------------------------------|
| POST   | /api/me/runs             | simpan satu lari (ringkasan + titik GPS)      |
| GET    | /api/me/runs             | riwayat lari saya + total (?before_id=&limit=)|
| GET    | /api/me/runs/<id>        | detail: jalur lengkap + pace tiap km          |
| DELETE | /api/me/runs/<id>        | hapus lari                                    |

Web admin (header  X-API-Key):

| GET    | /api/runs                | semua lari semua user (?user_id=&search=)     |
| GET    | /api/runs/<id>           | detail lari siapa saja                        |

Cara kerja:
  1. Selama lari, HP menghitung jarak, waktu, dan pace dari titik GPS
     (tidak perlu internet). Titik disimpan di memori HP.
  2. Saat user menekan Simpan, SEMUA data dikirim SEKALI ke POST /api/me/runs.
  3. Server memvalidasi, menghitung ulang pace rata-rata, meringkas jalur
     (preview), lalu menyimpan ke tabel runs + run_points dalam SATU transaksi.
  4. Halaman Riwayat memanggil GET /api/me/runs (ringan: hanya preview),
     detail memanggil GET /api/me/runs/<id> (titik lengkap).
"""
import json
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, request
from pymysql.err import IntegrityError

from auth import require_api_key, require_firebase_user
from db import execute, execute_many, get_db, query_all, query_one
from responses import error, ok

bp = Blueprint("run_api", __name__, url_prefix="/api/me")
admin_bp = Blueprint("run_admin_api", __name__, url_prefix="/api")

MAX_POINTS = 20000          # +-100 km dengan 1 titik tiap 5 meter
MAX_DISTANCE_M = 300_000    # 300 km
MAX_DURATION_S = 24 * 3600  # 24 jam
MIN_DISTANCE_M = 10         # lari < 10 meter dianggap tidak sengaja
PREVIEW_POINTS = 40         # jumlah titik untuk gambar kecil di daftar
DEFAULT_LIMIT = 20

RUN_FIELDS = (
    "r.id, r.user_id, r.client_id, r.started_at, r.finished_at, r.distance_m, "
    "r.duration_s, r.avg_pace_s, r.start_label, r.splits, r.preview, r.created_at"
)


# ================================================================
#  Fungsi bantu
# ================================================================
def _need_login_first():
    return error("User belum terdaftar. Panggil POST /api/me/login terlebih dahulu.", 404)


def _parse_time(value) -> datetime | None:
    """'2026-12-22T06:15:00Z' -> datetime UTC tanpa zona (format kolom DATETIME).
    Waktu tanpa zona dianggap sudah UTC."""
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is not None:
        t = t.astimezone(timezone.utc).replace(tzinfo=None)
    return t.replace(microsecond=0)


def _utc_iso(t: datetime | None) -> str | None:
    """Kirim waktu dengan akhiran Z (UTC) -> Flutter: DateTime.parse(..).toLocal()
    menampilkan jam yang benar walau jam server (UTC) berbeda dengan HP (WIB)."""
    return t.isoformat() + "Z" if t else None


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _avg_pace(distance_m: int, duration_s: int) -> int | None:
    """Pace = detik per kilometer. Dihitung SERVER, bukan dipercaya dari HP."""
    if distance_m <= 0:
        return None
    return round(duration_s / (distance_m / 1000))


def _preview(points: list[list[float]], n: int = PREVIEW_POINTS) -> list[list[float]]:
    """Ambil +-n titik berjarak sama dari jalur (titik awal & akhir selalu ikut)."""
    if len(points) <= n:
        return [[p[0], p[1]] for p in points]
    step = (len(points) - 1) / (n - 1)
    return [[points[round(i * step)][0], points[round(i * step)][1]] for i in range(n)]


def validate_run(body: dict) -> tuple[dict, dict]:
    """Validasi isi POST /api/me/runs. Mengembalikan (data_bersih, errors)."""
    errors: dict[str, str] = {}

    client_id = body.get("client_id")
    if not isinstance(client_id, str) or not 1 <= len(client_id.strip()) <= 64:
        errors["client_id"] = "client_id wajib diisi (1-64 karakter)"

    started_at = _parse_time(body.get("started_at"))
    finished_at = _parse_time(body.get("finished_at"))
    if started_at is None:
        errors["started_at"] = "Format waktu ISO 8601, contoh 2026-12-22T06:15:00Z"
    if finished_at is None:
        errors["finished_at"] = "Format waktu ISO 8601, contoh 2026-12-22T06:45:00Z"
    elif started_at and finished_at < started_at:
        errors["finished_at"] = "Waktu selesai tidak boleh sebelum waktu mulai"

    distance_m = body.get("distance_m")
    if not _is_int(distance_m) or not MIN_DISTANCE_M <= distance_m <= MAX_DISTANCE_M:
        errors["distance_m"] = f"Jarak harus bilangan bulat {MIN_DISTANCE_M}-{MAX_DISTANCE_M} meter"

    duration_s = body.get("duration_s")
    if not _is_int(duration_s) or not 1 <= duration_s <= MAX_DURATION_S:
        errors["duration_s"] = f"Durasi harus bilangan bulat 1-{MAX_DURATION_S} detik"
    elif started_at and finished_at and duration_s > (finished_at - started_at).total_seconds() + 60:
        errors["duration_s"] = "Durasi lari lebih lama dari selisih waktu mulai-selesai"

    # points: [[lat, lng, elapsed_s], ...]
    points = body.get("points")
    clean_points: list[list] = []
    if not isinstance(points, list) or not 2 <= len(points) <= MAX_POINTS:
        errors["points"] = f"points wajib berisi 2-{MAX_POINTS} titik [lat, lng, detik]"
    else:
        for i, p in enumerate(points):
            if (
                not isinstance(p, list)
                or len(p) != 3
                or not all(_is_num(x) for x in p)
                or not -90 <= p[0] <= 90
                or not -180 <= p[1] <= 180
                or p[2] < 0
            ):
                errors["points"] = f"Titik ke-{i} tidak valid, contoh benar: [-6.2, 106.8, 12]"
                break
            clean_points.append([round(p[0], 6), round(p[1], 6), int(p[2])])

    # splits: [{"km": 1, "distance_m": 1000, "duration_s": 352}, ...]
    splits = body.get("splits", [])
    clean_splits: list[dict] = []
    if not isinstance(splits, list) or len(splits) > 500:
        errors["splits"] = "splits harus berupa list (maksimal 500)"
    else:
        for i, s in enumerate(splits):
            if (
                not isinstance(s, dict)
                or not _is_int(s.get("km"))
                or not _is_int(s.get("distance_m"))
                or not _is_int(s.get("duration_s"))
                or s["distance_m"] <= 0
                or s["duration_s"] < 0
            ):
                errors["splits"] = (
                    f"Split ke-{i} tidak valid, contoh benar: "
                    '{"km": 1, "distance_m": 1000, "duration_s": 352}'
                )
                break
            clean_splits.append({"km": s["km"], "distance_m": s["distance_m"], "duration_s": s["duration_s"]})

    label = body.get("start_label")
    if label is not None and (not isinstance(label, str) or len(label) > 150):
        errors["start_label"] = "start_label maksimal 150 karakter"

    data = {
        "client_id": client_id.strip() if isinstance(client_id, str) else None,
        "started_at": started_at,
        "finished_at": finished_at,
        "distance_m": distance_m,
        "duration_s": duration_s,
        "start_label": (label or "").strip() or None,
        "points": clean_points,
        "splits": clean_splits,
    }
    return data, errors


def clean_run(row: dict, with_user: bool = False) -> dict:
    """Baris tabel runs -> JSON untuk aplikasi / web."""
    run = {
        "id": row["id"],
        "client_id": row["client_id"],
        "started_at": _utc_iso(row["started_at"]),
        "finished_at": _utc_iso(row["finished_at"]),
        "distance_m": row["distance_m"],
        "duration_s": row["duration_s"],
        "avg_pace_s": row["avg_pace_s"],
        "start_label": row["start_label"],
        "splits": json.loads(row["splits"]) if isinstance(row.get("splits"), str) else (row.get("splits") or []),
        "preview": json.loads(row["preview"]) if isinstance(row.get("preview"), str) else (row.get("preview") or []),
    }
    if with_user:
        run["user"] = {"id": row["user_id"], "name": row.get("user_name"), "email": row.get("user_email")}
    return run


def _points_of(run_id: int) -> list[list]:
    rows = query_all("SELECT lat, lng, elapsed_s FROM run_points WHERE run_id = %s ORDER BY seq", (run_id,))
    return [[float(r["lat"]), float(r["lng"]), r["elapsed_s"]] for r in rows]


def _summary(user_id: int | None = None) -> dict:
    """Total semua lari (dan 7 hari terakhir) — untuk kepala halaman Riwayat & Dashboard."""
    where, params = ("WHERE user_id = %s", [user_id]) if user_id else ("", [])
    week_ago = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)
    row = query_one(
        "SELECT COUNT(*) AS total_runs, COALESCE(SUM(distance_m), 0) AS total_distance_m, "
        "  COALESCE(SUM(duration_s), 0) AS total_duration_s, "
        "  COALESCE(MAX(distance_m), 0) AS longest_distance_m, "
        "  COALESCE(SUM(CASE WHEN started_at >= %s THEN distance_m END), 0) AS week_distance_m "
        f"FROM runs {where}",
        [week_ago, *params],
    )
    return {k: int(v) for k, v in row.items()}


# ================================================================
#  1. SIMPAN LARI
# ================================================================
@bp.post("/runs")
@require_firebase_user
def save_run():
    """Body JSON:
    {
      "client_id": "uid-1766384100000",
      "started_at": "2026-12-22T06:15:00Z", "finished_at": "2026-12-22T06:47:10Z",
      "distance_m": 5020, "duration_s": 1752, "start_label": "Jl. Anggrek",
      "splits": [{"km": 1, "distance_m": 1000, "duration_s": 352}, ...],
      "points": [[-6.200001, 106.816666, 0], [-6.200045, 106.816701, 3], ...]
    }"""
    if g.user is None:
        return _need_login_first()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return error("Body harus JSON", 400)
    data, errors = validate_run(body)
    if errors:
        return error("Data lari tidak valid", 422, errors)

    # Sudah pernah disimpan (HP mengirim ulang karena sinyal putus)? -> kembalikan yang lama
    old = query_one(
        f"SELECT {RUN_FIELDS} FROM runs r WHERE r.user_id = %s AND r.client_id = %s",
        (g.user["id"], data["client_id"]),
    )
    if old:
        return ok(clean_run(old), "Lari ini sudah tersimpan sebelumnya")

    db = get_db()
    db.begin()  # TRANSAKSI: runs + run_points tersimpan semua, atau tidak sama sekali
    try:
        run_id = execute(
            "INSERT INTO runs (user_id, client_id, started_at, finished_at, distance_m, duration_s, "
            " avg_pace_s, start_label, splits, preview) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                g.user["id"],
                data["client_id"],
                data["started_at"],
                data["finished_at"],
                data["distance_m"],
                data["duration_s"],
                _avg_pace(data["distance_m"], data["duration_s"]),
                data["start_label"],
                json.dumps(data["splits"]),
                json.dumps(_preview(data["points"])),
            ),
        )
        execute_many(
            "INSERT INTO run_points (run_id, seq, lat, lng, elapsed_s) VALUES (%s, %s, %s, %s, %s)",
            [(run_id, i, p[0], p[1], p[2]) for i, p in enumerate(data["points"])],
        )
        db.commit()
    except IntegrityError:  # dua kiriman yang sama datang bersamaan -> pakai yang sudah ada
        db.rollback()
        old = query_one(
            f"SELECT {RUN_FIELDS} FROM runs r WHERE r.user_id = %s AND r.client_id = %s",
            (g.user["id"], data["client_id"]),
        )
        return ok(clean_run(old), "Lari ini sudah tersimpan sebelumnya")
    except Exception:
        db.rollback()
        raise

    row = query_one(f"SELECT {RUN_FIELDS} FROM runs r WHERE r.id = %s", (run_id,))
    return ok(clean_run(row), "Lari tersimpan", 201)


# ================================================================
#  2. RIWAYAT LARI SAYA
# ================================================================
@bp.get("/runs")
@require_firebase_user
def list_runs():
    """?limit=20 (maks 50) dan ?before_id=<id terakhir> untuk halaman berikutnya."""
    if g.user is None:
        return _need_login_first()
    try:
        limit = min(max(int(request.args.get("limit", DEFAULT_LIMIT)), 1), 50)
        before_id = int(request.args["before_id"]) if request.args.get("before_id") else None
    except ValueError:
        return error("limit dan before_id harus angka", 422)

    sql = f"SELECT {RUN_FIELDS} FROM runs r WHERE r.user_id = %s"
    params: list = [g.user["id"]]
    if before_id:
        sql += " AND r.id < %s"
        params.append(before_id)
    rows = query_all(sql + " ORDER BY r.id DESC LIMIT %s", [*params, limit + 1])  # +1 -> cek has_more
    return ok(
        [clean_run(r) for r in rows[:limit]],
        has_more=len(rows) > limit,
        summary=_summary(g.user["id"]),
    )


@bp.get("/runs/<int:run_id>")
@require_firebase_user
def get_run(run_id):
    if g.user is None:
        return _need_login_first()
    row = query_one(
        f"SELECT {RUN_FIELDS} FROM runs r WHERE r.id = %s AND r.user_id = %s",
        (run_id, g.user["id"]),
    )
    if row is None:  # lari milik user lain juga 404 (tidak membocorkan keberadaannya)
        return error("Data lari tidak ditemukan", 404)
    return ok({**clean_run(row), "points": _points_of(run_id)})


@bp.delete("/runs/<int:run_id>")
@require_firebase_user
def delete_run(run_id):
    if g.user is None:
        return _need_login_first()
    if not execute("DELETE FROM runs WHERE id = %s AND user_id = %s", (run_id, g.user["id"])):
        return error("Data lari tidak ditemukan", 404)
    return ok(None, "Lari dihapus")


# ================================================================
#  3. WEB ADMIN — riwayat lari semua user
# ================================================================
@admin_bp.before_request
@require_api_key
def _check_admin():
    return None


ADMIN_SELECT = (
    f"SELECT {RUN_FIELDS}, u.name AS user_name, u.email AS user_email "
    "FROM runs r JOIN users u ON u.id = r.user_id"
)


@admin_bp.get("/runs")
def admin_list_runs():
    """?user_id=3  atau  ?search=budi (nama / email)."""
    sql, params = ADMIN_SELECT + " WHERE 1=1", []
    user_id = request.args.get("user_id", "").strip()
    if user_id:
        if not user_id.isdigit():
            return error("user_id harus angka", 422)
        sql += " AND r.user_id = %s"
        params.append(int(user_id))
    search = request.args.get("search", "").strip()
    if search:
        sql += " AND (u.name LIKE %s OR u.email LIKE %s)"
        params += [f"%{search}%", f"%{search}%"]
    rows = query_all(sql + " ORDER BY r.id DESC LIMIT 200", params)
    return ok(
        [clean_run(r, with_user=True) for r in rows],
        total=len(rows),
        summary=_summary(int(user_id) if user_id else None),
    )


@admin_bp.get("/runs/<int:run_id>")
def admin_get_run(run_id):
    row = query_one(ADMIN_SELECT + " WHERE r.id = %s", (run_id,))
    if row is None:
        return error("Data lari tidak ditemukan", 404)
    return ok({**clean_run(row, with_user=True), "points": _points_of(run_id)})
