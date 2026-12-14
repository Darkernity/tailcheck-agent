"""One local SQLite file shared by the HTTP server and the one-shot patrol."""
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import policy
from coingecko import is_mint


def bounded(name, default, low, high):
    value = int(os.environ.get(name, default))
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class WatchError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def validate(mint):
    if not is_mint(mint):
        raise WatchError(400, "Enter a full Solana mint (base58, exactly 32 decoded bytes).")


SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS watchlist (
    mint TEXT PRIMARY KEY NOT NULL, added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    window INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
    roster TEXT NOT NULL, synthetic INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS observations (
    mint TEXT NOT NULL, window INTEGER NOT NULL REFERENCES runs(window),
    observed_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('baseline','change','no_change','error')),
    record TEXT NOT NULL, PRIMARY KEY(mint, window)
);
CREATE INDEX IF NOT EXISTS run_counts ON observations(window, status);
PRAGMA user_version = 1;
COMMIT;
"""


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("TAILCHECK_DB", Path(__file__).parent / "var/tailcheck.sqlite3"))
        self.limit = bounded("WATCHLIST_LIMIT", 10, 1, 30)
        self.interval = bounded("PATROL_INTERVAL_MINUTES", 30, 30, 1440)
        self.writable = os.environ.get("WATCHLIST_WRITES", "1") == "1"
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        with self.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript(SCHEMA)
            elif version != 1:
                raise WatchError(503, "Unsupported watch database version.")

    @contextmanager
    def connection(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def edit(self, mint, *, remove=False, added_at=None):
        validate(mint)
        if not self.writable:
            raise WatchError(403, "The shared list is currently read-only.")
        with self.connection(write=True) as db:
            row = db.execute("SELECT added_at FROM watchlist WHERE mint=?", (mint,)).fetchone()
            if remove:
                if row and added_at is not None and row[0] != added_at:
                    raise WatchError(409, "This mint was re-added. Refresh before removing it.")
                db.execute("DELETE FROM watchlist WHERE mint=?", (mint,))
                return {"mint": mint, "removed": bool(row)}
            if row:
                return {"mint": mint, "added_at": row[0], "added": False}
            if db.execute("SELECT count(*) FROM watchlist").fetchone()[0] >= self.limit:
                raise WatchError(409, "The shared watchlist is full.")
            at = iso(utc())
            db.execute("INSERT INTO watchlist VALUES (?,?)", (mint, at))
            return {"mint": mint, "added_at": at, "added": True}

    def enroll(self, mints):
        """One capacity decision and commit. No wallet identity in SQLite."""
        if not self.writable:
            raise WatchError(403, "The shared list is currently read-only.")
        added, existing, truncated = [], [], []
        with self.connection(write=True) as db:
            roster = self.roster(db)
            active = {row["mint"] for row in roster[:self.limit]}
            for mint in dict.fromkeys(mints):
                validate(mint)
                if mint in active:
                    existing.append(mint)
                elif len(active) >= self.limit:
                    truncated.append(mint)
                else:
                    db.execute("INSERT INTO watchlist VALUES (?,?)", (mint, iso(utc())))
                    active.add(mint)
                    added.append(mint)
        return {"added": added, "already_watched": existing, "truncated": truncated,
                "truncated_count": len(truncated), "limit": self.limit,
                "interval_minutes": self.interval, "eligible_count": len(added)+len(existing)+len(truncated)}

    @staticmethod
    def roster(db):
        return [dict(row) for row in db.execute("SELECT * FROM watchlist ORDER BY added_at, mint")]

    @staticmethod
    def summary(db, run):
        if not run:
            return None
        counts = dict(db.execute("SELECT status, count(*) FROM observations WHERE window=? GROUP BY status",
                                 (run["window"],)))
        total = len(json.loads(run["roster"]))
        errors = counts.get("error", 0)
        status = "running" if not run["finished_at"] else (
            "empty" if not total else "error" if errors == total else "partial" if errors else "ok")
        return {"window": run["window"], "started_at": run["started_at"], "finished_at": run["finished_at"],
                "status": status, "total": total, "counts": counts, "synthetic": bool(run["synthetic"])}

    def read(self):
        with self.connection() as db:
            run = db.execute("SELECT * FROM runs ORDER BY window DESC LIMIT 1").fetchone()
            items = self.roster(db)
            for item in items:
                last = db.execute("SELECT * FROM observations WHERE mint=? "
                                  "ORDER BY window DESC LIMIT 1", (item["mint"],)).fetchone()
                item["latest"] = ({"window": last["window"], "observed_at": last["observed_at"],
                                   "status": last["status"], "synthetic": json.loads(last["record"])["synthetic"]}
                                  if last else None)
            return {"items": items, "limit": self.limit, "writable": self.writable,
                    "interval_minutes": self.interval, "last_run": self.summary(db, run),
                    "server_time": iso(utc())}

    @staticmethod
    def decode(row):
        return {"window": row["window"], "observed_at": row["observed_at"], "status": row["status"],
                **json.loads(row["record"])}

    def history(self, mint, before=None, limit=30):
        validate(mint)
        if type(limit) is not int or not 1 <= limit <= 60 or (
                before is not None and (type(before) is not int or not 0 < before < 2**63)):
            raise WatchError(400, "Use a positive window cursor and a limit from 1 to 60.")
        with self.connection() as db:
            rows = db.execute("SELECT * FROM observations WHERE mint=? AND window<? "
                              "ORDER BY window DESC LIMIT ?", (mint, before or 2**63-1, limit + 1)).fetchall()
            return {"mint": mint, "observations": [self.decode(row) for row in rows[:limit]],
                    "next_before": rows[limit-1]["window"] if len(rows) > limit else None}

    def previous(self, mint):
        with self.connection() as db:
            row = db.execute("SELECT * FROM observations WHERE mint=? AND status!='error' "
                             "ORDER BY window DESC LIMIT 1", (mint,)).fetchone()
            return self.decode(row) if row else None

    def alerts(self, mint=None, before=None, limit=30):
        if mint is not None:
            validate(mint)
        if not 1 <= limit <= 60:
            raise WatchError(400, "Use a limit from 1 to 60.")
        # A window can contain many mints. The tie-breaker keeps pages lossless.
        window, last = 2**63-1, ""
        if before is not None:
            value, _, last = before.partition(".")
            validate(last)
            window = int(value)
            if not 0 < window < 2**63:
                raise WatchError(400, "Invalid window cursor.")
        with self.connection() as db:
            total = db.execute("""
                SELECT count(*) FROM observations o JOIN runs r ON r.window=o.window
                WHERE r.synthetic=0 AND o.status IN ('change','error') AND (? IS NULL OR o.mint=?)
            """, (mint, mint)).fetchone()[0]
            rows = db.execute("""
                SELECT o.* FROM observations o JOIN runs r ON r.window=o.window
                WHERE r.synthetic=0 AND o.status IN ('change','error')
                  AND (? IS NULL OR o.mint=?) AND o.window<=?
                  AND (o.window<? OR o.mint>?)
                ORDER BY o.window DESC, o.mint LIMIT ?
            """, (mint, mint, window, window, last, limit+1)).fetchall()
        items = [{"mint": row["mint"], **self.decode(row)} for row in rows[:limit]]
        cursor = f"{items[-1]['window']}.{items[-1]['mint']}" if len(rows) > limit else None
        return {"items": items, "total": total, "next_before": cursor}

    def active(self, item):
        with self.connection() as db:
            return bool(db.execute("SELECT 1 FROM watchlist WHERE mint=? AND added_at=?",
                                   (item["mint"], item["added_at"])).fetchone())

    def latest_run(self):
        with self.connection() as db:
            return db.execute("SELECT * FROM runs ORDER BY window DESC LIMIT 1").fetchone()

    def start(self, window, at, synthetic):
        with self.connection(write=True) as db:
            latest = db.execute("SELECT * FROM runs ORDER BY window DESC LIMIT 1").fetchone()
            if latest and latest["window"] >= window:
                return latest
            roster = self.roster(db)
            # A reduced operator limit leaves old entries visible but cannot silently skip them.
            for item in roster[self.limit:]:
                item["over_limit"] = True
            if (latest and latest["finished_at"] and latest["window"] + self.interval*60 == window
                    and bool(latest["synthetic"]) == synthetic):
                self.prioritize(db, latest, roster)
            db.execute("INSERT INTO runs VALUES (?,?,NULL,?,?)", (window, at, json.dumps(roster), synthetic))
            return db.execute("SELECT * FROM runs WHERE window=?", (window,)).fetchone()

    @staticmethod
    def events(db, window):
        rows = db.execute("SELECT * FROM observations WHERE window=? AND status IN ('change','error') "
                          "ORDER BY mint", (window,))
        return {row["mint"]: {**Store.decode(row), "mint": row["mint"]} for row in rows}

    def prioritize(self, db, latest, roster):
        # Rebuild the complete decision before scheduling. Never import a queue
        # from the browser, an earlier interval, another enrollment or a replay.
        events = self.events(db, latest["window"])
        if not events:
            return
        mode = "synthetic" if latest["synthetic"] else "worker"
        expected = policy.receipts([policy.project(r) for r in events.values()], self.interval, mode)
        if any(events[r["event"]["mint"]].get("priority_receipt") != r for r in expected):
            return  # old workers have no receipts
        old = {i["mint"]: i["added_at"] for i in json.loads(latest["roster"])}
        priority = {r["event"]["mint"]: r for r in expected if r["rank"]}
        for position, item in enumerate(roster, 1):
            mint = item["mint"]
            if mint in priority and old.get(mint) == item["added_at"] and not item.get("over_limit"):
                item["priority_from"] = priority[mint]["sha256"]
                item["priority_rank"] = priority[mint]["rank"]
                item["original_position"] = position
        roster.sort(key=lambda item: item.get("priority_rank", policy.CAP + 1))

    def pending(self, run):
        with self.connection() as db:
            done = {r[0] for r in db.execute("SELECT mint FROM observations WHERE window=?", (run["window"],))}
        return [item for item in json.loads(run["roster"]) if item["mint"] not in done]

    def stop_reason(self, window):
        with self.connection() as db:
            for row in db.execute("SELECT record FROM observations WHERE window=? AND status='error'", (window,)):
                reason = json.loads(row[0]).get("stop")
                if reason:
                    return reason

    def save(self, run, mint, at, status, record):
        with self.connection(write=True) as db:
            db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                       (mint, run["window"], at, status,
                        json.dumps({**record, "synthetic": bool(run["synthetic"])}, allow_nan=False)))

    def finish(self, run, at):
        with self.connection(write=True) as db:
            window = run["window"]
            current = db.execute("SELECT * FROM runs WHERE window=?", (window,)).fetchone()
            if current["finished_at"]:
                return
            events = self.events(db, window)
            mode = "synthetic" if current["synthetic"] else "worker"
            # Publish the complete window and all receipts in one commit. The
            # v1 JSON column keeps both pre-upgrade reads and rollback intact.
            for receipt in policy.receipts([policy.project(r) for r in events.values()], self.interval, mode):
                mint = receipt["event"]["mint"]
                record = {k: v for k, v in events[mint].items()
                          if k not in ("window", "mint", "status", "observed_at")}
                record["priority_receipt"] = receipt
                db.execute("UPDATE observations SET record=? WHERE window=? AND mint=?",
                           (json.dumps(record, allow_nan=False), window, mint))
            db.execute("UPDATE runs SET finished_at=? WHERE window=?", (at, window))
