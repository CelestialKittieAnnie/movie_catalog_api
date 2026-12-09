"""Shared SQLite database helpers and diff-safe .py data-file synchronization."""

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

CREATE TABLE IF NOT EXISTS books (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    author      TEXT NOT NULL,
    year        INTEGER NOT NULL,
    read        INTEGER NOT NULL DEFAULT 0,
    rating      REAL
);

CREATE TABLE IF NOT EXISTS _py_snapshots (
    source       TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    items_json   TEXT NOT NULL
);
"""


def _file_sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _load_snapshot(conn, source):
    row = conn.execute(
        "SELECT content_hash, items_json FROM _py_snapshots WHERE source = ?",
        (source,),
    ).fetchone()
    if row:
        return row[0], json.loads(row[1])
    return None, {}


def _save_snapshot(conn, source, content_hash, items_by_key):
    conn.execute(
        """
        INSERT INTO _py_snapshots (source, content_hash, items_json)
        VALUES (?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
            content_hash = excluded.content_hash,
            items_json = excluded.items_json
        """,
        (source, content_hash, json.dumps(items_by_key, sort_keys=True)),
    )


def _bootstrap_legacy_sync(conn, source, current_hash, curr_by_key):
    """Migrate from older _seed_sync table if already synced without overwriting DB edits."""
    has_legacy = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='_seed_sync'"
    ).fetchone()
    if not has_legacy:
        return False
    legacy = conn.execute(
        "SELECT content_hash FROM _seed_sync WHERE source = ?", (source,)
    ).fetchone()
    if legacy and legacy[0] == current_hash:
        _save_snapshot(conn, source, current_hash, curr_by_key)
        return True
    return False


def _sync_movies_from_py(conn):
    py_path = os.path.join(BASE_DIR, "movies_data.py")
    if not os.path.exists(py_path):
        return

    current_hash = _file_sha256(py_path)
    prev_hash, prev_by_key = _load_snapshot(conn, "movies_data.py")
    if prev_hash == current_hash:
        return

    import movies_data
    importlib.reload(movies_data)

    curr_by_key = {}
    for idx, m in enumerate(movies_data.movies):
        item = {
            "id": m.get("id"),
            "title": m["title"],
            "director": m["director"],
            "year": m["year"],
            "watched": bool(m.get("watched", False)),
            "rating": m.get("rating"),
        }
        key = str(item["id"]) if item["id"] is not None else f"auto:{idx}"
        curr_by_key[key] = item

    if prev_hash is None and _bootstrap_legacy_sync(conn, "movies_data.py", current_hash, curr_by_key):
        return

    director_ids = {
        name: row_id
        for row_id, name in conn.execute("SELECT id, name FROM directors").fetchall()
    }

    for key, item in curr_by_key.items():
        if prev_by_key.get(key) == item:
            continue

        d_name = item["director"]
        if d_name not in director_ids:
            cur = conn.execute("INSERT INTO directors (name) VALUES (?)", (d_name,))
            director_ids[d_name] = cur.lastrowid

        m_id = item["id"]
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
                    item["title"],
                    item["year"],
                    director_ids[d_name],
                    int(item["watched"]),
                    item["rating"],
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO movies (title, year, director_id, watched, rating) VALUES (?, ?, ?, ?, ?)",
                (
                    item["title"],
                    item["year"],
                    director_ids[d_name],
                    int(item["watched"]),
                    item["rating"],
                ),
            )
            item["id"] = cur.lastrowid

    for old_key, old_item in prev_by_key.items():
        if old_key not in curr_by_key and old_item.get("id") is not None:
            conn.execute("DELETE FROM movies WHERE id = ?", (old_item["id"],))

    _save_snapshot(conn, "movies_data.py", current_hash, curr_by_key)


def _sync_tv_shows_from_py(conn):
    py_path = os.path.join(BASE_DIR, "tv_shows_data.py")
    if not os.path.exists(py_path):
        return

    current_hash = _file_sha256(py_path)
    prev_hash, prev_by_key = _load_snapshot(conn, "tv_shows_data.py")
    if prev_hash == current_hash:
        return

    import tv_shows_data
    importlib.reload(tv_shows_data)

    curr_by_key = {}
    for idx, s in enumerate(tv_shows_data.tv_shows):
        item = {
            "id": s.get("id"),
            "title": s["title"],
            "genre": s["genre"],
            "year": s["year"],
            "rating": float(s["rating"]),
        }
        key = str(item["id"]) if item["id"] is not None else f"auto:{idx}"
        curr_by_key[key] = item

    if prev_hash is None and _bootstrap_legacy_sync(conn, "tv_shows_data.py", current_hash, curr_by_key):
        return

    for key, item in curr_by_key.items():
        if prev_by_key.get(key) == item:
            continue

        s_id = item["id"]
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
                (s_id, item["title"], item["genre"], item["year"], item["rating"]),
            )
        else:
            cur = conn.execute(
                "INSERT INTO tv_shows (title, genre, year, rating) VALUES (?, ?, ?, ?)",
                (item["title"], item["genre"], item["year"], item["rating"]),
            )
            item["id"] = cur.lastrowid

    for old_key, old_item in prev_by_key.items():
        if old_key not in curr_by_key and old_item.get("id") is not None:
            conn.execute("DELETE FROM tv_shows WHERE id = ?", (old_item["id"],))

    _save_snapshot(conn, "tv_shows_data.py", current_hash, curr_by_key)


def _sync_books_from_py(conn):
    py_path = os.path.join(BASE_DIR, "books_data.py")
    if not os.path.exists(py_path):
        return

    current_hash = _file_sha256(py_path)
    prev_hash, prev_by_key = _load_snapshot(conn, "books_data.py")
    if prev_hash == current_hash:
        return

    import books_data
    importlib.reload(books_data)

    curr_by_key = {}
    for idx, b in enumerate(books_data.books):
        item = {
            "id": b.get("id"),
            "title": b["title"],
            "author": b["author"],
            "year": int(b["year"]),
            "read": bool(b.get("read", False)),
            "rating": b.get("rating"),
        }
        key = str(item["id"]) if item["id"] is not None else f"auto:{idx}"
        curr_by_key[key] = item

    for key, item in curr_by_key.items():
        if prev_by_key.get(key) == item:
            continue

        b_id = item["id"]
        if b_id is not None:
            conn.execute(
                """
                INSERT INTO books (id, title, author, year, read, rating)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    author = excluded.author,
                    year = excluded.year,
                    read = excluded.read,
                    rating = excluded.rating
                """,
                (b_id, item["title"], item["author"], item["year"], int(item["read"]), item["rating"]),
            )
        else:
            cur = conn.execute(
                "INSERT INTO books (title, author, year, read, rating) VALUES (?, ?, ?, ?, ?)",
                (item["title"], item["author"], item["year"], int(item["read"]), item["rating"]),
            )
            item["id"] = cur.lastrowid

    for old_key, old_item in prev_by_key.items():
        if old_key not in curr_by_key and old_item.get("id") is not None:
            conn.execute("DELETE FROM books WHERE id = ?", (old_item["id"],))

    _save_snapshot(conn, "books_data.py", current_hash, curr_by_key)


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


def _ensure_book_columns(conn):
    cols = {row[1] for row in conn.execute("PRAGMA table_info(books)").fetchall()}
    migrated = False
    if "read" not in cols:
        conn.execute("ALTER TABLE books ADD COLUMN read INTEGER NOT NULL DEFAULT 0")
        migrated = True
    if "rating" not in cols:
        conn.execute("ALTER TABLE books ADD COLUMN rating REAL")
        migrated = True
    if migrated:
        conn.execute("DELETE FROM _py_snapshots WHERE source = 'books_data.py'")


def ensure_db(seed=True):
    """Create tables if missing and sync movies_data.py, tv_shows_data.py, and books_data.py."""
    conn = sqlite3.connect(DATABASE)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _ensure_book_columns(conn)

    if seed:
        _sync_movies_from_py(conn)
        _sync_tv_shows_from_py(conn)
        _sync_books_from_py(conn)

    conn.commit()
    conn.close()
