"""Tips, outcomes and check history in the same SQLite file as messages."""
import json, sqlite3, time

SCHEMA = """
CREATE TABLE IF NOT EXISTS tips(
 id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER NOT NULL, msg_id INTEGER NOT NULL,
 idx INTEGER NOT NULL DEFAULT 0, channel_name TEXT, received_at INTEGER, data TEXT NOT NULL,
 original TEXT, ru_text TEXT, event_status TEXT NOT NULL DEFAULT 'Unknown', status_checked_at INTEGER,
 outcome TEXT NOT NULL DEFAULT 'pending', outcome_source TEXT, settled_at INTEGER,
 first_check_at INTEGER, next_check_at INTEGER, retries INTEGER NOT NULL DEFAULT 0,
 version INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1, UNIQUE(channel_id, msg_id, idx));
CREATE INDEX IF NOT EXISTS idx_due ON tips(outcome, next_check_at);
CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY AUTOINCREMENT, tip_id INTEGER, at INTEGER,
 kind TEXT, source TEXT, status TEXT, detail TEXT);
"""

class TipStore:
    def __init__(self, db):
        self.db = db
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        with self.db:
            if "pick_key" not in {r["name"] for r in self.db.execute("PRAGMA table_info(tips)")}:
                self.db.execute("ALTER TABLE tips ADD COLUMN pick_key TEXT")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_channel_pick ON tips(channel_id, pick_key)")

    def upsert(self, channel_id, msg_id, idx, channel_name, data, original, ru_text, received_at, first_check_at):
        """Returns (tip_id, 'created' | 'updated' | 'same'). Edits never create a second tip."""
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
        row = self.db.execute("SELECT id, data, outcome FROM tips WHERE channel_id=? AND msg_id=? AND idx=?",
                              (channel_id, msg_id, idx)).fetchone()
        with self.db:
            if row:
                if row["data"] == payload:
                    self.db.execute("UPDATE tips SET active=1 WHERE id=?", (row["id"],))
                    return row["id"], "same"
                reset = row["outcome"] in ("pending", "unknown")
                self.db.execute(
                    "UPDATE tips SET data=?, original=?, ru_text=?, version=version+1, active=1, pick_key=NULL" +
                    (", outcome='pending', retries=0, first_check_at=?, next_check_at=?" if reset else "") +
                    " WHERE id=?", (payload, original, ru_text) + ((first_check_at, first_check_at) if reset else ()) + (row["id"],))
                self.add_check(row["id"], "edit", "telegram", "edited", "tip text changed", int(time.time()))
                return row["id"], "updated"
            cur = self.db.execute(
                "INSERT INTO tips(channel_id,msg_id,idx,channel_name,received_at,data,original,ru_text,first_check_at,next_check_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)", (channel_id, msg_id, idx, channel_name, received_at, payload, original,
                                                 ru_text, first_check_at, first_check_at))
            return cur.lastrowid, "created"

    def for_post(self, channel_id, msg_id):
        rows = self.db.execute("SELECT * FROM tips WHERE channel_id=? AND msg_id=? ORDER BY idx", (channel_id, msg_id))
        return {r["idx"]: dict(dict(r), data=json.loads(r["data"])) for r in rows}

    def duplicate(self, channel_id, msg_id, idx, key):
        if not key:
            return None
        return self.db.execute(
            "SELECT id, msg_id FROM tips WHERE channel_id=? AND pick_key=? AND active=1"
            " AND NOT (msg_id=? AND idx=?) ORDER BY id LIMIT 1", (channel_id, key, msg_id, idx)).fetchone()

    def finish_once(self, tip_id, outcome, source, event_status, note, now):
        # Outcome and its audit row commit together. A confirmed outcome cannot be replayed.
        with self.db:
            cur = self.db.execute(
                "UPDATE tips SET outcome=?, outcome_source=?, settled_at=?, event_status=?, status_checked_at=?"
                " WHERE id=? AND active=1 AND (outcome='pending' OR (outcome='unknown' AND ?<>'unknown'))",
                (outcome, source, now, event_status, now, tip_id, outcome))
            if cur.rowcount:
                self.db.execute("INSERT INTO checks(tip_id,at,kind,source,status,detail) VALUES(?,?,?,?,?,?)",
                                (tip_id, now, "outcome", source or "-", outcome, note))
            return bool(cur.rowcount)

    def deactivate_extra(self, channel_id, msg_id, keep):
        """An edit that removes tips from a post takes them out of the statistics."""
        with self.db:
            self.db.execute("UPDATE tips SET active=0 WHERE channel_id=? AND msg_id=? AND idx>=? AND outcome IN ('pending','unknown')", (channel_id, msg_id, keep))

    def get(self, tip_id):
        r = self.db.execute("SELECT * FROM tips WHERE id=?", (tip_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["data"] = json.loads(d["data"])
        return d

    def update(self, tip_id, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.db:
            self.db.execute(f"UPDATE tips SET {cols} WHERE id=?", tuple(fields.values()) + (tip_id,))

    def add_check(self, tip_id, kind, source, status, detail, at):
        self.db.execute("INSERT INTO checks(tip_id,at,kind,source,status,detail) VALUES(?,?,?,?,?,?)",
                        (tip_id, at, kind, source, status, detail))
        self.db.commit()

    def checks(self, tip_id):
        return [dict(r) for r in self.db.execute("SELECT * FROM checks WHERE tip_id=? ORDER BY id", (tip_id,))]

    def reset_unresolved(self, now):
        return len(self.reset_unresolved_ids(now))

    def reset_unresolved_ids(self, now):
        with self.db:
            return self._reset_unresolved(now)

    def _reset_unresolved(self, now):
        return [row[0] for row in self.db.execute(
            "UPDATE tips SET event_status='Unknown', status_checked_at=NULL, outcome='pending',"
            " outcome_source=NULL, settled_at=NULL, first_check_at=?, next_check_at=?, retries=0"
            " WHERE active=1 AND event_status='unresolved' AND outcome IN ('pending','unknown') RETURNING id", (now, now))]

    def queue_immediate_checks(self, now):
        with self.db:
            self._reset_unresolved(now)
            return [row[0] for row in self.db.execute(
                "UPDATE tips SET next_check_at=? WHERE active=1 AND outcome='pending' RETURNING id", (now,))]

    def due(self, now):
        return [r["id"] for r in self.db.execute(
            "SELECT id FROM tips WHERE active=1 AND outcome='pending' AND next_check_at<=? ORDER BY next_check_at", (now,))]

    def outcomes(self):
        return [dict(r) for r in self.db.execute("SELECT channel_name, outcome FROM tips WHERE active=1")]
