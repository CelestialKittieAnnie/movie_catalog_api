"""Shared SQLite database helpers and live .py data-file synchronization."""

import hashlib
import importlib
import json
import os
import sqlite3
from flask import g

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, "movies.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS directors (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movies (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    year        INTEGER NOT NULL,
    director_id INTEGER NOT NULL,
    watched     INTEGER NOT NULL,
    rating      REAL,
    FOREIGN KEY (director_id) REFERENCES directors(id)
);

CREATE TABLE IF NOT EXISTS tv_shows (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    genre       TEXT NOT NULL,
    year        INTEGER NOT NULL,
    rating      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS _seed_sync (
    source       TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    synced_ids   TEXT NOT NULL
);
"""


def _file_sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _sync_movies_from_py(conn):
    py_path = os.path.join(BASE_DIR, "movies_data.py")
    if not os.path.exists(py_path):
        return

    current_hash = _file_sha256(py_path)
    row = conn.execute(
        "SELECT content_hash, synced_ids FROM _seed_sync WHERE source = ?",
        ("movies_data.py",),
    ).fetchone()

    if row and row[0] == current_hash:
        return

    import movies_data
    importlib.reload(movies_data)

    prev_ids = set(json.loads(row[1])) if row else set()
    # On initial migration of an already-seeded DB, recognize existing initial rows
    if row is None:
        existing = conn.execute("SELECT id FROM movies").fetchall()
        if existing and all(
            any(m.get("id") == r[0] for m in movies_data.movies) for r in existing
        ):
            prev_ids = {r[0] for r in existing}

    director_ids = {
        name: row_id
        for row_id, name in conn.execute("SELECT id, name FROM directors").fetchall()
    }

    current_ids = []
    for m in movies_data.movies:
        d_name = m["director"]
        if d_name not in director_ids:
            cur = conn.execute("INSERT INTO directors (name) VALUES (?)", (d_name,))
            director_ids[d_name] = cur.lastrowid

        m_id = m.get("id")
        if m_id is not None:
            conn.execute(
                """
                INSERT INTO movies (id, title, year, director_id, watched, rating)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    year = excluded.year,
                    director_id = excluded.director_id,
                    watched = excluded.watched,
                    rating = excluded.rating
                """,
                (
                    m_id,
                    m["title"],
                    m["year"],
                    director_ids[d_name],
                    int(bool(m.get("watched", False))),
                    m.get("rating"),
                ),
            )
            current_ids.append(m_id)
        else:
            existing_m = conn.execute(
                "SELECT id FROM movies WHERE title = ? AND year = ?",
                (m["title"], m["year"]),
            ).fetchone()
            if existing_m:
                conn.execute(
                    "UPDATE movies SET director_id = ?, watched = ?, rating = ? WHERE id = ?",
                    (
                        director_ids[d_name],
                        int(bool(m.get("watched", False))),
                        m.get("rating"),
                        existing_m[0],
                    ),
                )
                current_ids.append(existing_m[0])
            else:
                cur = conn.execute(
                    "INSERT INTO movies (title, year, director_id, watched, rating) VALUES (?, ?, ?, ?, ?)",
                    (
                        m["title"],
                        m["year"],
                        director_ids[d_name],
                        int(bool(m.get("watched", False))),
                        m.get("rating"),
                    ),
                )
                current_ids.append(cur.lastrowid)

    removed_ids = prev_ids - set(current_ids)
    for rid in removed_ids:
        conn.execute("DELETE FROM movies WHERE id = ?", (rid,))

    conn.execute(
        """
        INSERT INTO _seed_sync (source, content_hash, synced_ids)
        VALUES (?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
            content_hash = excluded.content_hash,
            synced_ids = excluded.synced_ids
        """,
        ("movies_data.py", current_hash, json.dumps(current_ids)),
    )


def _sync_tv_shows_from_py(conn):
    py_path = os.path.join(BASE_DIR, "tv_shows_data.py")
    if not os.path.exists(py_path):
        return

    current_hash = _file_sha256(py_path)
    row = conn.execute(
        "SELECT content_hash, synced_ids FROM _seed_sync WHERE source = ?",
        ("tv_shows_data.py",),
    ).fetchone()

    if row and row[0] == current_hash:
        return

    import tv_shows_data
    importlib.reload(tv_shows_data)

    prev_ids = set(json.loads(row[1])) if row else set()
    if row is None:
        existing = conn.execute("SELECT id FROM tv_shows").fetchall()
        if existing and all(
            any(s.get("id") == r[0] for s in tv_shows_data.tv_shows) for r in existing
        ):
            prev_ids = {r[0] for r in existing}

    current_ids = []
    for s in tv_shows_data.tv_shows:
        s_id = s.get("id")
        if s_id is not None:
            conn.execute(
                """
                INSERT INTO tv_shows (id, title, genre, year, rating)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    genre = excluded.genre,
                    year = excluded.year,
                    rating = excluded.rating
                """,
                (s_id, s["title"], s["genre"], s["year"], float(s["rating"])),
            )
            current_ids.append(s_id)
        else:
            existing_s = conn.execute(
                "SELECT id FROM tv_shows WHERE title = ? AND year = ?",
                (s["title"], s["year"]),
            ).fetchone()
            if existing_s:
                conn.execute(
                    "UPDATE tv_shows SET genre = ?, rating = ? WHERE id = ?",
                    (s["genre"], float(s["rating"]), existing_s[0]),
                )
                current_ids.append(existing_s[0])
            else:
                cur = conn.execute(
                    "INSERT INTO tv_shows (title, genre, year, rating) VALUES (?, ?, ?, ?)",
                    (s["title"], s["genre"], s["year"], float(s["rating"])),
                )
                current_ids.append(cur.lastrowid)

    removed_ids = prev_ids - set(current_ids)
    for rid in removed_ids:
        conn.execute("DELETE FROM tv_shows WHERE id = ?", (rid,))

    conn.execute(
        """
        INSERT INTO _seed_sync (source, content_hash, synced_ids)
        VALUES (?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
            content_hash = excluded.content_hash,
            synced_ids = excluded.synced_ids
        """,
        ("tv_shows_data.py", current_hash, json.dumps(current_ids)),
    )


def get_db():
    """Return a per-request SQLite connection, syncing any .py data-file edits."""
    if "db" not in g:
        ensure_db(seed=True)
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(exception=None):
    """Close the per-request SQLite connection on app context teardown."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def ensure_db(seed=True):
    """Create tables if missing and sync movies_data.py / tv_shows_data.py changes."""
    conn = sqlite3.connect(DATABASE)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)

    if seed:
        _sync_movies_from_py(conn)
        _sync_tv_shows_from_py(conn)

    conn.commit()
    conn.close()
