import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data.sqlite3"

def connect():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with connect() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL, price TEXT NOT NULL, address TEXT NOT NULL,
            details TEXT NOT NULL, photos TEXT, admin_id INTEGER,
            status TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, phone TEXT NOT NULL, request TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id INTEGER NOT NULL, publish_at TEXT NOT NULL,
            sent INTEGER DEFAULT 0
        )""")

def add_listing(title, price, address, details, photos, admin_id, status):
    with connect() as con:
        cur = con.execute(
            "INSERT INTO listings(title,price,address,details,photos,admin_id,status) VALUES(?,?,?,?,?,?,?)",
            (title, price, address, details, photos, admin_id, status)
        )
        return cur.lastrowid

def get_listing(listing_id):
    with connect() as con:
        row = con.execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
        return dict(row) if row else None

def list_listings(limit=10):
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM listings ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

def update_status(listing_id, status):
    with connect() as con:
        con.execute("UPDATE listings SET status=? WHERE id=?", (status, listing_id))

def add_lead(name, phone, request):
    with connect() as con:
        con.execute("INSERT INTO leads(name,phone,request) VALUES(?,?,?)", (name, phone, request))

def get_stats():
    with connect() as con:
        total = con.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        draft = con.execute("SELECT COUNT(*) FROM listings WHERE status='draft'").fetchone()[0]
        published = con.execute("SELECT COUNT(*) FROM listings WHERE status='published'").fetchone()[0]
        scheduled = con.execute("SELECT COUNT(*) FROM listings WHERE status='scheduled'").fetchone()[0]
        leads = con.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        return dict(total=total, draft=draft, published=published, scheduled=scheduled, leads=leads)

def add_schedule(listing_id, publish_at):
    with connect() as con:
        con.execute("INSERT INTO schedules(listing_id,publish_at,sent) VALUES(?,?,0)", (listing_id, publish_at))

def due_scheduled(now_iso):
    with connect() as con:
        rows = con.execute("""
            SELECT l.* FROM listings l
            JOIN schedules s ON s.listing_id=l.id
            WHERE s.sent=0 AND s.publish_at<=?
        """, (now_iso,)).fetchall()
        return [dict(r) for r in rows]

def mark_schedule_sent(listing_id):
    with connect() as con:
        con.execute("UPDATE schedules SET sent=1 WHERE listing_id=?", (listing_id,))


def due_scheduled(now_iso):
    with connect() as con:
        rows = con.execute(
            """
            SELECT l.* FROM listings l
            JOIN schedules s ON s.listing_id=l.id
            WHERE s.sent=0 AND s.publish_at<=?
            """,
            (now_iso,),
        ).fetchall()
        return [dict(r) for r in rows]


def mark_schedule_sent(listing_id):
    with connect() as con:
        con.execute("UPDATE schedules SET sent=1 WHERE listing_id=?", (listing_id,))


def add_watch_chat(chat_ref: str) -> bool:
    clean = chat_ref.strip()
    if not clean:
        return False
    with connect() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO watch_chats(chat_ref) VALUES(?)", (clean,)
        )
        return cur.rowcount > 0


def remove_watch_chat(chat_ref: str) -> bool:
    clean = chat_ref.strip()
    with connect() as con:
        cur = con.execute("DELETE FROM watch_chats WHERE chat_ref=?", (clean,))
        return cur.rowcount > 0


def list_watch_chats() -> list[str]:
    with connect() as con:
        rows = con.execute("SELECT chat_ref FROM watch_chats ORDER BY id ASC").fetchall()
        return [r["chat_ref"] for r in rows]


def is_duplicate_msg(text: str) -> bool:
    normalized = " ".join(text.lower().split())[:400]
    h = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    with connect() as con:
        exists = con.execute(
            "SELECT 1 FROM seen_msgs WHERE msg_hash=?", (h,)
        ).fetchone()
        if exists:
            return True
        con.execute("INSERT INTO seen_msgs(msg_hash) VALUES(?)", (h,))
        con.execute(
            "DELETE FROM seen_msgs WHERE rowid NOT IN (SELECT rowid FROM seen_msgs ORDER BY rowid DESC LIMIT 3000)"
        )
        return False
