"""SQLite store in data/tips.db. Survives restarts; one file to back up."""
import hashlib, re, sqlite3, time

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(
  channel_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, channel_name TEXT,
  content_hash TEXT NOT NULL, text TEXT, image_path TEXT, posted_at INTEGER,
  first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
  edit_count INTEGER NOT NULL DEFAULT 0, duplicate_of INTEGER,
  stage TEXT NOT NULL DEFAULT 'new', PRIMARY KEY(channel_id, msg_id));
CREATE INDEX IF NOT EXISTS idx_hash ON messages(channel_id, content_hash);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id INTEGER, msg_id INTEGER, at INTEGER, event TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

def normalize(text):
    return re.sub(r"\s+", " ", text or "").strip().lower()

def content_hash(text, image_digest=""):
    return hashlib.sha256((normalize(text) + "|" + (image_digest or "")).encode()).hexdigest()

class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def _hist(self, ch, mid, now, event, detail=""):
        self.db.execute("INSERT INTO history(channel_id,msg_id,at,event,detail) VALUES(?,?,?,?,?)",
                        (ch, mid, now, event, detail))

    def record(self, channel_id, channel_name, msg_id, text, image_digest="", image_path=None,
               posted_at=None, now=None, repost_window=48 * 3600):
        """Returns 'new', 'edited', 'unchanged' or 'repost'."""
        now = int(now or time.time())
        ts = int(posted_at or now)
        h = content_hash(text, image_digest)
        row = self.db.execute("SELECT content_hash FROM messages WHERE channel_id=? AND msg_id=?",
                              (channel_id, msg_id)).fetchone()
        with self.db:
            if row:
                if row[0] == h:
                    self.db.execute("UPDATE messages SET last_seen=? WHERE channel_id=? AND msg_id=?",
                                    (now, channel_id, msg_id))
                    return "unchanged"
                self.db.execute("UPDATE messages SET content_hash=?, text=?, image_path=COALESCE(?, image_path),"
                                " last_seen=?, edit_count=edit_count+1, stage='new'"
                                " WHERE channel_id=? AND msg_id=?", (h, text, image_path, now, channel_id, msg_id))
                self._hist(channel_id, msg_id, now, "edited")
                return "edited"
            dup = self.db.execute(
                "SELECT msg_id FROM messages WHERE channel_id=? AND content_hash=? AND duplicate_of IS NULL"
                " AND ABS(COALESCE(posted_at, first_seen) - ?) <= ? ORDER BY COALESCE(posted_at, first_seen) LIMIT 1",
                (channel_id, h, ts, repost_window)).fetchone()
            self.db.execute(
                "INSERT INTO messages(channel_id,msg_id,channel_name,content_hash,text,image_path,posted_at,"
                "first_seen,last_seen,duplicate_of,stage) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (channel_id, msg_id, channel_name, h, text, image_path, posted_at, now, now,
                 dup[0] if dup else None, "repost" if dup else "new"))
            self._hist(channel_id, msg_id, now, "repost" if dup else "received",
                       f"duplicate of {dup[0]}" if dup else "")
            return "repost" if dup else "new"

    def get_setting(self, key, default=None):
        r = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def set_setting(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, str(value)))

    def set_stage(self, channel_id, msg_id, stage):
        with self.db:
            self.db.execute("UPDATE messages SET stage=? WHERE channel_id=? AND msg_id=?", (stage, channel_id, msg_id))

    def queue_unresolved_posts(self):
        with self.db:
            return self.db.execute(
                "UPDATE messages SET stage='parse_recheck' WHERE stage IN ('parse_unresolved', 'ocr_alerted')").rowcount

    def queued_unresolved_posts(self, channel_id):
        return [r[0] for r in self.db.execute(
            "SELECT msg_id FROM messages WHERE channel_id=? AND stage='parse_recheck' ORDER BY msg_id", (channel_id,))]

    def count(self, where="1=1", args=()):
        return self.db.execute(f"SELECT COUNT(*) FROM messages WHERE {where}", args).fetchone()[0]

    def close(self):
        self.db.close()
