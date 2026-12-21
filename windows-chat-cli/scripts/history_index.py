"""Opt-in local SQLite index. Ordinary requests do not open or create a database."""
from contextlib import contextmanager, closing
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from bridge_contract import normalize
from read_policy import ReaderError, instant, strict_json

# Bound the data held by a single agent call, including searches for many large messages.
PAGE_BYTES = 4 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS records(
    scope TEXT NOT NULL, record_id TEXT NOT NULL, message_time TEXT, observed TEXT NOT NULL,
    normalized TEXT NOT NULL, document TEXT NOT NULL,
    PRIMARY KEY (scope, record_id));
CREATE INDEX IF NOT EXISTS record_times ON records(scope, message_time, observed);
CREATE INDEX IF NOT EXISTS record_order ON records(scope, coalesce(message_time, observed));
CREATE TABLE IF NOT EXISTS checkpoints(
    scope TEXT NOT NULL, origin TEXT NOT NULL, through TEXT NOT NULL,
    pending_end TEXT, token TEXT, PRIMARY KEY(scope, origin));
CREATE TABLE IF NOT EXISTS revisions(scope TEXT PRIMARY KEY, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pending_seen(
    scope TEXT NOT NULL, origin TEXT NOT NULL, kind TEXT NOT NULL, fingerprint TEXT NOT NULL,
    last_time TEXT, PRIMARY KEY(scope, origin, kind, fingerprint));
"""


def fingerprint(*values):
    return sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def scope(req):
    return fingerprint(req.app, req.backend, req.target)


def location(policy):
    root = Path(os.environ.get("CHATBRIDGE_INDEX_DIR", Path.home() / ".local/share/chatbridge/indexes"))
    if not root.is_absolute():
        raise ReaderError("invalid_index_path")
    # Prefix also avoids Windows device names (CON, NUL, etc.).
    path = root / ("agent-" + policy.agent + ".sqlite3")
    if path.is_symlink() or path.resolve() != path:
        raise ReaderError("invalid_index_path")
    return path


@contextmanager
def database(policy, write=False):
    try:
        path = location(policy)
        if not write and not path.is_file():
            yield None
            return
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
        uri = path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            if write:
                db.execute("PRAGMA secure_delete=ON")
                db.executescript(SCHEMA)
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
    except (sqlite3.Error, OSError, UnicodeError, ValueError, RecursionError):
        raise ReaderError("index_unavailable") from None


def revision(db, key):
    row = db.execute("SELECT version FROM revisions WHERE scope=?", (key,)).fetchone() if db else None
    return row[0] if row else 0


def bump(db, key):
    db.execute("""INSERT INTO revisions VALUES(?,1)
                  ON CONFLICT(scope) DO UPDATE SET version=version+1""", (key,))


def plan(req, policy):
    """Network/UI work is outside SQLite transactions. save() checks for competing writes."""
    key = scope(req)
    with database(policy) as db:
        version = revision(db, key)
        mark = db.execute("SELECT through,pending_end,token FROM checkpoints WHERE scope=? AND origin=?",
                          (key, req.start)).fetchone() if db and req.start else None
    if not mark or req.restart:
        return req, None, version
    through, pending, token = mark
    try:
        if (instant(through) != through or through < req.start or bool(pending) != bool(token)
                or (pending and (instant(pending) != pending or pending <= through))):
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        raise ReaderError("invalid_checkpoint") from None
    if pending and req.end != pending:
        raise ReaderError("resume_same_window")
    if through >= req.end:
        return None, None, version
    return replace(req, start=through), token, version


def next_batch(db, key, req, rows, cursor):
    """Reject repeated pages, cycles and backwards progress, even after a process restart."""
    owner = (key, req.start)
    if req.restart:
        db.execute("DELETE FROM pending_seen WHERE scope=? AND origin=?", owner)
    previous = db.execute("""SELECT MAX(last_time) FROM pending_seen
        WHERE scope=? AND origin=? AND kind='token'""", owner).fetchone()[0]
    if previous and rows and rows[0]["message_time"] < previous:
        raise ReaderError("stalled_checkpoint")
    try:
        db.executemany("INSERT INTO pending_seen VALUES(?,?,?,?,NULL)",
                       ((*owner, "row", row["record_id"]) for row in rows))
        if cursor:
            last = rows[-1]["message_time"] if rows else previous
            db.execute("INSERT INTO pending_seen VALUES(?,?,?,?,?)", (*owner, "token", fingerprint(cursor), last))
        else:
            db.execute("DELETE FROM pending_seen WHERE scope=? AND origin=?", owner)
    except sqlite3.IntegrityError:
        raise ReaderError("stalled_checkpoint") from None


def save(req, effective, policy, version, rows, coverage, cursor):
    """Commit a batch and its progress atomically. Unknown coverage never advances the watermark."""
    key = scope(req)
    added = changed = 0
    complete = coverage.get("complete") is True and coverage.get("time_range_verified") is True
    partial = coverage.get("resumable") is True and bool(cursor) and not complete
    with database(policy, write=True) as db:
        if revision(db, key) != version:
            raise ReaderError("index_changed")
        if req.start:
            if not (complete or partial):
                raise ReaderError("coverage_unknown")
            next_batch(db, key, req, rows, cursor if partial else None)
        for record in rows:
            rid = record["record_id"]
            doc = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            if len(doc.encode("utf-8")) > PAGE_BYTES:
                raise ReaderError("record_too_large")
            params = (record["message_time"], record["observed_at"], normalize(record["text"] or ""),
                      doc, key, rid)
            old = db.execute("SELECT document FROM records WHERE scope=? AND record_id=?", (key, rid)).fetchone()
            if old:
                previous = json.loads(old[0])
                if previous.get("message_time") != record["message_time"]:
                    raise ReaderError("record_identity_conflict")
                # Prefer the initial observation for unchanged data, regardless of which
                # capture path returned it on a later pass.
                if dict(previous, observed_at=record["observed_at"], source=record["source"]) == record:
                    continue
                db.execute("""UPDATE records SET message_time=?,observed=?,normalized=?,document=?
                              WHERE scope=? AND record_id=?""", params)
                changed += 1
            else:
                db.execute("""INSERT INTO records(message_time,observed,normalized,document,scope,record_id)
                              VALUES(?,?,?,?,?,?)""", params)
                added += 1
        if req.start and (complete or partial):
            through = effective.end if complete else effective.start
            db.execute("INSERT OR REPLACE INTO checkpoints VALUES(?,?,?,?,?)",
                       (key, req.start, through, effective.end if partial else None, cursor if partial else None))
        bump(db, key)
    return dict(inserted=added, updated=changed, duplicates=len(rows) - added - changed,
                resume_pending=bool(partial), checkpoint_advanced=bool(req.start and complete),
                complete_through=effective.end if req.start and complete else None)


def inspect(req, policy):
    key = scope(req)
    where = ["scope=?"]
    params = [key]
    if req.start:
        where.append("message_time>=? AND message_time<?")
        params += [req.start, req.end]
    if req.query:
        where.append("instr(normalized,?)>0")
        params.append(normalize(req.query))
    condition = " AND ".join(where)
    purge = req.command == "purge-index"
    with database(policy, write=purge) as db:
        total = db.execute("SELECT count(*) FROM records WHERE " + condition, params).fetchone()[0] if db else 0
        if purge:
            db.execute("DELETE FROM records WHERE scope=?", (key,))
            db.execute("DELETE FROM checkpoints WHERE scope=?", (key,))
            db.execute("DELETE FROM pending_seen WHERE scope=?", (key,))
            bump(db, key)
            return dict(deleted=total, checkpoints_cleared=True)
        if req.command == "index-status":
            marks = db.execute("""SELECT origin,through,pending_end FROM checkpoints
                                  WHERE scope=? ORDER BY origin DESC LIMIT 20""", (key,)) if db else []
            return dict(count=total, checkpoints=[dict(start=a, complete_through=b if a != b else None,
                                                       pending_end=c) for a, b, c in marks])
        out = dict(count=total, count_only=not req.text,
                   coverage=dict(scope="local_index", complete=False, time_range_verified=False,
                                 limit=req.limit, offset=req.offset, more=total > req.offset + req.limit,
                                 revision=revision(db, key)))
        if req.text:
            sql = ("SELECT document,record_id,message_time FROM records WHERE " + condition +
                   " ORDER BY coalesce(message_time,observed),rowid LIMIT ? OFFSET ?")
            rows = db.execute(sql, [*params, req.limit, req.offset]) if db else []
            records, used = [], 0
            for doc, rid, stamp in rows:
                used += len(doc.encode("utf-8"))
                if used > PAGE_BYTES:
                    if not records:
                        raise ReaderError("record_too_large")
                    out["coverage"]["byte_limit_reached"] = True
                    break
                record = strict_json(doc)
                if (not isinstance(record, dict) or record.get("untrusted") is not True
                        or record.get("app") != req.app or record.get("target") != req.target
                        or record.get("backend") != req.backend or record.get("record_id") != rid
                        or "message_time" not in record or record["message_time"] != stamp
                        or (req.start and (not stamp or not req.start <= stamp < req.end))):
                    raise ReaderError("index_unavailable")
                records.append(record)
            after = req.offset + len(records)
            out["coverage"]["more"] = after < total
            if after < total:
                if after <= 1000000:
                    out["coverage"]["next_offset"] = after
                else:
                    out["next_action"] = "narrow_index_query"
            out.update(records=records, returned=len(records))
        return out
