"""Memory: what broke before, what was tried and how it ended, in a small SQLite file."""
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from . import containers


def connect():
    containers.DATA.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(containers.DATA / "history.db")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE IF NOT EXISTS incidents (id INTEGER PRIMARY KEY, happened_at TEXT NOT NULL, broken TEXT NOT NULL,"
        " container TEXT NOT NULL, action TEXT NOT NULL, cause TEXT NOT NULL, outcome TEXT NOT NULL)"
    )
    return db


def now(ago=timedelta()):
    return (datetime.now(UTC) - ago).isoformat(timespec="seconds")


def local_time(moment):
    return moment.astimezone().strftime("%d %b %Y, %H:%M")


def record(broken, proposal, outcome):
    names = ", ".join(f"{name} ({state})" for name, state in broken.items())
    values = (now(), names, proposal["container"], proposal["action"], proposal["cause"], outcome)
    with closing(connect()) as db, db:
        db.execute(
            "INSERT INTO incidents (happened_at, broken, container, action, cause, outcome) VALUES (?, ?, ?, ?, ?, ?)",
            values,
        )


def recent(limit):
    """Newest first."""
    with closing(connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM incidents ORDER BY id DESC LIMIT ?", (limit,))]


def times_today(container):
    """How often this container needed a fix in the last 24 hours."""
    query = "SELECT count(*) FROM incidents WHERE container = ? AND happened_at > ?"
    with closing(connect()) as db:
        return db.execute(query, (container, now(ago=timedelta(days=1)))).fetchone()[0]


def for_agent():
    lines = [
        f"- {i['happened_at']}: {i['broken']}. Cause: {i['cause']} Fix: {i['action']} on {i['container']}. Result: {i['outcome']}"
        for i in recent(5)
    ]
    return "\n".join(lines) or "None yet."
