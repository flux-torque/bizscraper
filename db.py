"""
SQLite persistence layer for scraped businesses.

Everything a scrape produces is stored here so the Dashboard can query,
filter, and export the full history — not just the last run.
"""

import os
import secrets
import sqlite3
from datetime import datetime, timezone

from werkzeug.security import generate_password_hash, check_password_hash

# DB path is overridable via env so a deploy can point it at a persistent
# volume (e.g. DB_PATH=/data/businesses.db on the server).
DB_PATH = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(__file__), "businesses.db")

# Lead-workflow statuses, in progression order. First is the default.
STATUSES = ["Unattended", "Initiated", "FollowUp", "Dead"]

# Admin roles.
ROLE_MASTER = "master"
ROLE_COADMIN = "coadmin"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")  # tolerate brief write locks under gunicorn
    return conn


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db():
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS businesses (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                biz_id        TEXT UNIQUE,
                osm_type      TEXT,
                osm_id        INTEGER,
                name          TEXT NOT NULL,
                category      TEXT NOT NULL,
                city          TEXT NOT NULL,
                address       TEXT,
                phone         TEXT,
                website       TEXT,
                email         TEXT,
                opening_hours TEXT,
                lat           REAL,
                lon           REAL,
                source        TEXT DEFAULT 'OpenStreetMap',
                query_id      TEXT,
                query_name    TEXT,
                status        TEXT DEFAULT 'Unattended',
                scraped_at    TEXT,
                UNIQUE(osm_type, osm_id, category)
            )
            """
        )
        # A log of every search run — the source of truth for CID numbering.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS queries (
                seq        INTEGER PRIMARY KEY AUTOINCREMENT,
                query_id   TEXT UNIQUE,
                query_name TEXT,
                source     TEXT,
                city       TEXT,
                created_at TEXT
            )
            """
        )
        # Dedicated counter for BIZ identifiers so they are never reused,
        # even after rows are deleted.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS id_counter (name TEXT PRIMARY KEY, value INTEGER)"
        )
        conn.execute("INSERT OR IGNORE INTO id_counter (name, value) VALUES ('biz', 0)")

        # Key/value settings — holds the Flask secret key and the API key,
        # generated at runtime so no secrets live in the code.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)"
        )
        # Dashboard admins (master + co-admins).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admins (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role          TEXT NOT NULL DEFAULT 'coadmin',
                created_by    TEXT,
                created_at    TEXT
            )
            """
        )

        conn.execute("CREATE INDEX IF NOT EXISTS idx_city ON businesses(city)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_category ON businesses(category)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_query ON businesses(query_id)")

        try:
            conn.execute("PRAGMA journal_mode=WAL")  # better read/write concurrency
        except sqlite3.OperationalError:
            pass

        _migrate(conn)
        _migrate_query_id_format(conn)

    # Optionally create the master admin from environment variables (used on a
    # fresh deploy). Never overwrites an existing master.
    seed_master_from_env()


def _migrate_query_id_format(conn):
    """Reformat legacy short QueryIds (CID + <7 digits) to the 10-char form
    (CID + 7 digits), in both queries and businesses. Idempotent."""
    rows = conn.execute("SELECT query_id FROM queries WHERE query_id LIKE 'CID%'").fetchall()
    for (old,) in rows:
        num = old[3:]
        if not num.isdigit():
            continue
        new = f"CID{int(num):07d}"
        if new != old:
            conn.execute("UPDATE queries SET query_id = ? WHERE query_id = ?", (new, old))
            conn.execute("UPDATE businesses SET query_id = ? WHERE query_id = ?", (new, old))


def _migrate(conn):
    """Add columns / backfill for databases created by earlier versions."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(businesses)")}
    if "query_id" not in cols:
        conn.execute("ALTER TABLE businesses ADD COLUMN query_id TEXT")
    if "query_name" not in cols:
        conn.execute("ALTER TABLE businesses ADD COLUMN query_name TEXT")
    if "status" not in cols:
        conn.execute("ALTER TABLE businesses ADD COLUMN status TEXT DEFAULT 'Unattended'")
    if "biz_id" not in cols:
        conn.execute("ALTER TABLE businesses ADD COLUMN biz_id TEXT")
        # Backfill BIZ ids for any pre-existing rows.
        rows = conn.execute("SELECT id FROM businesses WHERE biz_id IS NULL ORDER BY id").fetchall()
        for r in rows:
            conn.execute("UPDATE businesses SET biz_id = ? WHERE id = ?",
                         (_next_biz_id(conn), r[0]))


def _next_biz_id(conn):
    """Atomically hand out the next unique BIZ id (10 chars, e.g. BIZ0000001)."""
    conn.execute("UPDATE id_counter SET value = value + 1 WHERE name = 'biz'")
    value = conn.execute("SELECT value FROM id_counter WHERE name = 'biz'").fetchone()[0]
    return f"BIZ{value:07d}"


# ------------------------------------------------------------------ writes

def create_query(query_name, source, city):
    """Register a search and return its unique QueryId (e.g. CID0001)."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO queries (query_name, source, city, created_at) VALUES (?,?,?,?)",
            (query_name, source, city, _now()),
        )
        qid = f"CID{cur.lastrowid:07d}"  # 10-char QueryId, e.g. CID0000015
        conn.execute("UPDATE queries SET query_id = ? WHERE seq = ?", (qid, cur.lastrowid))
    return qid


def save_businesses(rows, category, city, source="OpenStreetMap",
                    query_id=None, query_name=None):
    """Insert scraped rows, assigning a unique BIZ id to each new one.

    Returns (added, duplicates_skipped).
    """
    now = _now()
    added = 0
    with get_conn() as conn:
        for r in rows:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO businesses
                    (osm_type, osm_id, name, category, city, address, phone,
                     website, email, opening_hours, lat, lon, source,
                     query_id, query_name, status, scraped_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    r.get("osm_type"), r.get("osm_id"), r["name"], category, city,
                    r.get("address"), r.get("phone"), r.get("website"),
                    r.get("email"), r.get("opening_hours"), r.get("lat"),
                    r.get("lon"), source, query_id, query_name, "Unattended", now,
                ),
            )
            if cur.rowcount > 0:  # genuinely new row -> give it a BIZ id
                conn.execute("UPDATE businesses SET biz_id = ? WHERE id = ?",
                             (_next_biz_id(conn), cur.lastrowid))
                added += 1
    return added, len(rows) - added


def add_manual_records(records, query_id, query_name,
                       default_city="Manual", default_category="Manual", source="Manual"):
    """Insert manually-provided records, each getting a fresh BIZ id.

    Manual rows use a NULL osm id so they never collide on the dedup key.
    Returns the number added.
    """
    now = _now()
    added = 0
    with get_conn() as conn:
        for r in records:
            name = (r.get("name") or "").strip()
            if not name:
                continue
            city = (r.get("city") or default_city or "Manual").strip()
            category = (r.get("category") or default_category or "Manual").strip()
            cur = conn.execute(
                """
                INSERT INTO businesses
                    (osm_type, osm_id, name, category, city, address, phone,
                     website, email, opening_hours, lat, lon, source,
                     query_id, query_name, status, scraped_at)
                VALUES ('manual', NULL, ?,?,?,?,?,?,?,?,NULL,NULL,?,?,?,?,?)
                """,
                (
                    name, category, city, r.get("address", ""), r.get("phone", ""),
                    r.get("website", ""), r.get("email", ""), r.get("opening_hours", ""),
                    source, query_id, query_name, "Unattended", now,
                ),
            )
            conn.execute("UPDATE businesses SET biz_id = ? WHERE id = ?",
                         (_next_biz_id(conn), cur.lastrowid))
            added += 1
    return added


def update_status(biz_id, status):
    """Set the workflow status of one business by its BIZ id. Returns bool."""
    if status not in STATUSES:
        return False
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE businesses SET status = ? WHERE biz_id = ?", (status, biz_id)
        )
    return cur.rowcount > 0


def clear_all():
    """Delete every saved business (BIZ counter is preserved). Returns count."""
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM businesses")
    return cur.rowcount


# ------------------------------------------------------------------ reads

def _build_where(filters):
    """Turn a dict of optional filters into a SQL WHERE clause + params."""
    clauses, params = [], []
    if filters.get("q"):
        clauses.append("(name LIKE ? OR address LIKE ? OR biz_id LIKE ?)")
        term = f"%{filters['q']}%"
        params += [term, term, term]
    if filters.get("city"):
        clauses.append("city = ?")
        params.append(filters["city"])
    if filters.get("category"):
        clauses.append("category = ?")
        params.append(filters["category"])
    if filters.get("has_phone") == "1":
        clauses.append("phone IS NOT NULL AND phone != ''")
    elif filters.get("has_phone") == "0":
        clauses.append("(phone IS NULL OR phone = '')")
    if filters.get("has_website") == "1":
        clauses.append("website IS NOT NULL AND website != ''")
    elif filters.get("has_website") == "0":
        clauses.append("(website IS NULL OR website = '')")
    if filters.get("query_id"):
        clauses.append("query_id = ?")
        params.append(filters["query_id"])
    if filters.get("status"):
        clauses.append("status = ?")
        params.append(filters["status"])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def query_businesses(filters, limit=2000):
    where, params = _build_where(filters)
    sql = f"SELECT * FROM businesses{where} ORDER BY id DESC LIMIT ?"
    with get_conn() as conn:
        rows = conn.execute(sql, params + [limit]).fetchall()
    return [dict(r) for r in rows]


def get_leads(query_id, count):
    """Unattended records for a query that HAVE a phone but DON'T have a website.

    This is the core work-queue: reachable businesses with no site yet that you
    haven't actioned. Once a lead's status changes it drops out of this list.
    """
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM businesses
            WHERE query_id = ?
              AND status = 'Unattended'
              AND phone IS NOT NULL AND phone != ''
              AND (website IS NULL OR website = '')
            ORDER BY id ASC
            LIMIT ?
            """,
            (query_id, count),
        ).fetchall()
    return [dict(r) for r in rows]


def get_filter_options():
    with get_conn() as conn:
        cities = [r[0] for r in conn.execute(
            "SELECT DISTINCT city FROM businesses ORDER BY city").fetchall()]
        cats = [r[0] for r in conn.execute(
            "SELECT DISTINCT category FROM businesses ORDER BY category").fetchall()]
        queries = [
            {"id": r[0], "name": r[1]}
            for r in conn.execute(
                """
                SELECT query_id, query_name FROM queries
                WHERE query_id IN (SELECT DISTINCT query_id FROM businesses
                                   WHERE query_id IS NOT NULL)
                ORDER BY seq DESC
                """
            ).fetchall()
        ]
    return {"cities": cities, "categories": cats, "queries": queries, "statuses": STATUSES}


def get_analytics():
    """Detailed rollup for the Analytics view."""
    with get_conn() as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(*)                                                             AS total,
                COUNT(DISTINCT city)                                                 AS cities,
                COUNT(DISTINCT category)                                             AS categories,
                COUNT(DISTINCT query_id)                                             AS queries,
                SUM(CASE WHEN phone   IS NOT NULL AND phone   != '' THEN 1 ELSE 0 END) AS with_phone,
                SUM(CASE WHEN website IS NOT NULL AND website != '' THEN 1 ELSE 0 END) AS with_website,
                SUM(CASE WHEN phone IS NOT NULL AND phone != ''
                          AND (website IS NULL OR website = '') THEN 1 ELSE 0 END)   AS phone_no_website
            FROM businesses
            """
        ).fetchone()
        total = totals["total"] or 0

        by_status = {s: 0 for s in STATUSES}
        for r in conn.execute("SELECT status, COUNT(*) c FROM businesses GROUP BY status"):
            if r["status"] in by_status:
                by_status[r["status"]] = r["c"]

        by_source = {r["source"]: r["c"] for r in conn.execute(
            "SELECT source, COUNT(*) c FROM businesses GROUP BY source ORDER BY c DESC")}

        top_cities = [{"city": r["city"], "count": r["c"]} for r in conn.execute(
            "SELECT city, COUNT(*) c FROM businesses GROUP BY city ORDER BY c DESC LIMIT 8")]

        top_categories = [{"category": r["category"], "count": r["c"]} for r in conn.execute(
            "SELECT category, COUNT(*) c FROM businesses GROUP BY category ORDER BY c DESC LIMIT 8")]

    with_phone = totals["with_phone"] or 0
    with_website = totals["with_website"] or 0
    return {
        "total": total,
        "cities": totals["cities"] or 0,
        "categories": totals["categories"] or 0,
        "queries": totals["queries"] or 0,
        "with_phone": with_phone,
        "without_phone": total - with_phone,
        "with_website": with_website,
        "without_website": total - with_website,
        "phone_no_website": totals["phone_no_website"] or 0,
        "by_status": by_status,
        "attended": total - by_status.get("Unattended", 0),
        "by_source": by_source,
        "top_cities": top_cities,
        "top_categories": top_categories,
    }


# ------------------------------------------------------------------ settings

def get_setting(key, default=None):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key, value):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def ensure_secret(key, nbytes=32):
    """Return the stored secret for `key`, generating+persisting one if absent."""
    val = get_setting(key)
    if not val:
        val = secrets.token_urlsafe(nbytes)
        set_setting(key, val)
    return val


# ------------------------------------------------------------------ admins

def create_admin(username, password, role=ROLE_COADMIN, created_by=None):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO admins (username, password_hash, role, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (username.strip(), generate_password_hash(password), role, created_by, _now()),
        )


def verify_admin(username, password):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM admins WHERE username = ?", (username.strip(),)).fetchone()
    if row and check_password_hash(row["password_hash"], password):
        return {"id": row["id"], "username": row["username"], "role": row["role"]}
    return None


def list_admins():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, username, role, created_by, created_at FROM admins ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]


def delete_admin(admin_id):
    """Delete a co-admin. Master admins can never be deleted. Returns bool."""
    with get_conn() as conn:
        row = conn.execute("SELECT role FROM admins WHERE id = ?", (admin_id,)).fetchone()
        if not row or row["role"] == ROLE_MASTER:
            return False
        conn.execute("DELETE FROM admins WHERE id = ?", (admin_id,))
    return True


def has_master():
    with get_conn() as conn:
        n = conn.execute("SELECT COUNT(*) FROM admins WHERE role = ?", (ROLE_MASTER,)).fetchone()[0]
    return n > 0


def seed_master_from_env():
    """Create the master admin from MASTER_ADMIN_USERNAME/PASSWORD if no master
    exists yet. Lets a fresh deploy bootstrap without hardcoding credentials."""
    user = os.environ.get("MASTER_ADMIN_USERNAME", "").strip()
    pw = os.environ.get("MASTER_ADMIN_PASSWORD", "")
    if user and pw and not has_master():
        create_admin(user, pw, role=ROLE_MASTER, created_by="env")
