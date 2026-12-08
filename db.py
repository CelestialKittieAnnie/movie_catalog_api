"""Shared SQLite database helpers and schema initialization for Movie Catalog API."""

import os
import sqlite3
from flask import g

DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "movies.db")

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
"""


def get_db():
    """Return a per-request SQLite connection, ensuring tables exist first."""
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
    """Create tables if missing and optionally seed empty tables from *.py data files."""
    conn = sqlite3.connect(DATABASE)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)

    if seed:
        movie_count = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
        if movie_count == 0:
            from movies_data import movies as seed_movies

            director_ids = {}
            existing_dirs = conn.execute("SELECT id, name FROM directors").fetchall()
            for row_id, name in existing_dirs:
                director_ids[name] = row_id

            for m in seed_movies:
                d_name = m["director"]
                if d_name not in director_ids:
                    cur = conn.execute(
                        "INSERT INTO directors (name) VALUES (?)", (d_name,)
                    )
                    director_ids[d_name] = cur.lastrowid
                conn.execute(
                    "INSERT INTO movies (title, year, director_id, watched, rating)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (
                        m["title"],
                        m["year"],
                        director_ids[d_name],
                        int(bool(m.get("watched", False))),
                        m.get("rating"),
                    ),
                )

        tv_count = conn.execute("SELECT COUNT(*) FROM tv_shows").fetchone()[0]
        if tv_count == 0:
            from tv_shows_data import tv_shows as seed_tv_shows

            for s in seed_tv_shows:
                conn.execute(
                    "INSERT INTO tv_shows (title, genre, year, rating)"
                    " VALUES (?, ?, ?, ?)",
                    (s["title"], s["genre"], s["year"], float(s["rating"])),
                )

    conn.commit()
    conn.close()
