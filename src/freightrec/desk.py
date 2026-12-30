"""Local single-operator review desk. No payment or dispatch capability."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from .cli import _read
from .payables import match
from .reconcile.findings import digest
from .state_policy import validate_state_path


def actor():
    if os.name == "nt":
        import ctypes
        buf = ctypes.create_unicode_buffer(257)
        length = ctypes.c_ulong(len(buf))
        if not ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(length)):
            raise PermissionError
        return buf.value
    return str(os.geteuid())


def read_case(db, key):
    row = db.execute("SELECT state,version,evidence FROM cases WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("unknown case")
    history = db.execute("SELECT version,state,actor,reason,at FROM events WHERE id=? ORDER BY version",
                         (key,)).fetchall()
    return dict(id=key, state=row[0], version=row[1], evidence=json.loads(row[2]), history=history)


def run(path, action, packet=None, key=None, version=None, reason=None):
    path = validate_state_path(path)
    if not path.exists() and action != "submit":
        raise ValueError("desk does not exist")
    user = actor()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS operator(name TEXT PRIMARY KEY)")
        owner = db.execute("SELECT name FROM operator").fetchone()
        if not owner:
            db.execute("INSERT INTO operator VALUES (?)", (user,))
        elif owner != (user,):
            raise PermissionError
        db.execute("""CREATE TABLE IF NOT EXISTS cases(
            id TEXT PRIMARY KEY, invoice TEXT, shipment TEXT, po TEXT, receipt TEXT, state TEXT,
            version INTEGER, evidence TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS events(
            id TEXT, version INTEGER, state TEXT, actor TEXT, reason TEXT,
            at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(id,version))""")
        if action == "list":
            return [read_case(db, row[0]) for row in db.execute("SELECT id FROM cases ORDER BY rowid")]
        if action == "submit":
            key = digest(packet)
            if db.execute("SELECT 1 FROM cases WHERE id=?", (key,)).fetchone():
                return read_case(db, key)
            ev = match(packet)
            identity = tuple(ev.get(k) for k in ("invoice", "shipment", "po", "receipt_id"))
            if db.execute("SELECT 1 FROM cases WHERE (invoice=? OR shipment=? OR po=? OR receipt=?) AND state!='rejected'",
                          identity).fetchone():
                ev["reasons"].append("possible_duplicate")
            state = "queued" if ev["reasons"] else "approved"
            version, reason = 1, "rules"
            db.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?)",
                       (key, *identity, state, version, json.dumps(ev)))
        else:
            current = read_case(db, key)
            if version != current["version"] or type(version) is not int:
                raise ValueError("stale version")
            if action == "reject" and current["state"] == "queued" and reason in ("incorrect", "duplicate"):
                state = "rejected"
            elif action == "reopen" and current["state"] in ("approved", "rejected") and reason == "recheck":
                state = "queued"
            else:
                raise ValueError("invalid transition")
            version += 1
            db.execute("UPDATE cases SET state=?,version=? WHERE id=?", (state, version, key))
        db.execute("INSERT INTO events(id,version,state,actor,reason) VALUES(?,?,?,?,?)",
                   (key, version, state, user, reason))
        return read_case(db, key)


def penny(packet):
    return dict(packet, text=packet["text"].replace("125.00", "125.01").replace("197.50", "197.51"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["demo", "submit", "list", "reject", "reopen"])
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--db")
    parser.add_argument("--packet")
    parser.add_argument("--id")
    parser.add_argument("--version", type=int)
    parser.add_argument("--reason", choices=["incorrect", "duplicate", "recheck"])
    args = parser.parse_args()
    try:
        if args.action == "demo":
            packet = _read("fixtures/payables/pipe.json")
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "desk.db"
                first = run(path, "submit", penny(packet))
                run(path, "reject", key=first["id"], version=1, reason="incorrect")
                run(path, "reopen", key=first["id"], version=2, reason="recheck")
                values = run(path, "list") + [run(Path(tmp) / "clean.db", "submit", packet)]
                exception, clean = values
                if (clean["state"] != "approved" or exception["state"] != "queued"
                        or [row[1] for row in exception["history"]] != ["queued", "rejected", "queued"]
                        or exception["evidence"]["lines"][0]["delta"] != 1):
                    raise ValueError("demo verification failed")
        else:
            if not args.synthetic:
                raise PermissionError("synthetic use only")
            packet = _read(args.packet) if args.action == "submit" else None
            values = run(args.db, args.action, packet, args.id, args.version, args.reason)
        print(json.dumps(values, indent=2))
    except (ValueError, TypeError, IndexError, KeyError, OSError, sqlite3.Error, RecursionError):
        print("Refused. Check synthetic mode, timezone data, local path, operator, input, case version and action.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
