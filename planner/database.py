import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from .finlife import KST


def encode(value):
    return json.dumps(value, ensure_ascii=False)


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY, start TEXT NOT NULL, end TEXT NOT NULL,
                    created TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, session TEXT NOT NULL, run TEXT NOT NULL, event TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS event_session ON events(session,seq);
                CREATE TABLE IF NOT EXISTS memory (session TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def remember(self, session, value):
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO memory VALUES (?,?)", (session, encode(value)))

    def recall(self, session):
        with self.connection() as db:
            row = db.execute("SELECT value FROM memory WHERE session=?", (session,)).fetchone()
        return json.loads(row[0]) if row else {}

    def subscriber(self, session, run):
        def record(event):
            with self.connection() as db:
                db.execute("INSERT INTO events(session,run,event) VALUES(?,?,?)", (session, run, encode(event)))
        return record

    def logs(self):
        with self.connection() as db:
            return [dict(session_id=s, count=n, last_at=t) for s,n,t in db.execute(
                "SELECT session,count(*),max(json_extract(event,'$.at')) FROM events GROUP BY session ORDER BY max(seq) DESC")]

    def events(self, session):
        with self.connection() as db:
            return [dict(run_id=r, **json.loads(e)) for r,e in db.execute(
                "SELECT run,event FROM events WHERE session=? ORDER BY seq", (session,))]

    def delete_logs(self, session):
        with self.connection() as db:
            return db.execute("DELETE FROM events WHERE session=?", (session,)).rowcount

    def plans(self, plan_id=None):
        with self.connection() as db:
            if plan_id is None:
                rows = db.execute("SELECT payload FROM plans ORDER BY start,created").fetchall()
            else:
                rows = db.execute("SELECT payload FROM plans WHERE id=?", (plan_id,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def save(self, data, plan_id=None):
        start, end = data["review_at"], data["end_at"]
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if plan_id:
                row = db.execute("SELECT created FROM plans WHERE id=?", (plan_id,)).fetchone()
                if not row:
                    raise KeyError(plan_id)
                created = row[0]
            else:
                plan_id, created = uuid4().hex, datetime.now(KST).isoformat()
            conflicts = [json.loads(r[0]) for r in db.execute(
                "SELECT payload FROM plans WHERE id<>? AND start<? AND end>? ORDER BY start", (plan_id,end,start))]
            result = dict(data, id=plan_id, created_at=created)
            db.execute("INSERT OR REPLACE INTO plans VALUES (?,?,?,?,?)", (plan_id,start,end,created,encode(result)))
        return {"plan": result, "overlaps": conflicts}

    def delete_plan(self, plan_id):
        with self.connection() as db:
            return db.execute("DELETE FROM plans WHERE id=?", (plan_id,)).rowcount
