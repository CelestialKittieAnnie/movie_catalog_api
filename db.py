"""Shared SQLite database helpers, cover folders, and diff-safe .py synchronization."""

import hashlib
import importlib
import json
import os
import re
import shutil
import sqlite3
import urllib.parse
from flask import g

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, "movies.db")
COVERS_DIR = os.path.join(BASE_DIR, "covers")
VIDEOS_DIR = os.path.join(BASE_DIR, "videos")
COMICS_FILES_DIR = os.path.join(BASE_DIR, "comics_files")
BOOKS_FILES_DIR = os.path.join(BASE_DIR, "books_files")
ALL_CATEGORIES = ("movies", "tv_shows", "books", "comics", "video_games", "music")
ALL_COVER_CATEGORIES = ALL_CATEGORIES + ("collections", "tv_seasons", "tv_episodes", "comic_volumes")

MEDIA_CATEGORIES = [
    {
        "table": "comics",
        "tag": "Comics",
        "singular": "comic",
        "py_module": "comics_data",
        "py_attr": "comics",
        "creator_field": "author",
        "status_field": "read",
    },
    {
        "table": "video_games",
        "tag": "Video Games",
        "singular": "video game",
        "py_module": "video_games_data",
        "py_attr": "video_games",
        "creator_field": "developer",
        "status_field": "played",
    },
    {
        "table": "music",
        "tag": "Music",
        "singular": "music entry",
        "py_module": "music_data",
        "py_attr": "music",
        "creator_field": "artist",
        "status_field": "listened",
    },
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS directors (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collections (
    id          INTEGER PRIMARY KEY,
    category    TEXT NOT NULL,
    title       TEXT NOT NULL,
    overview    TEXT NOT NULL DEFAULT '',
    cover_url   TEXT
);

CREATE TABLE IF NOT EXISTS subcollections (
    id            INTEGER PRIMARY KEY,
    collection_id INTEGER NOT NULL,
    title         TEXT NOT NULL,
    overview      TEXT NOT NULL DEFAULT '',
    cover_url     TEXT,
    FOREIGN KEY (collection_id) REFERENCES collections(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS movies (
    id                    INTEGER PRIMARY KEY,
    title                 TEXT NOT NULL,
    genre                 TEXT NOT NULL,
    year                  INTEGER NOT NULL,
    director_id           INTEGER NOT NULL,
    watched               INTEGER NOT NULL,
    rating                REAL,
    cover_url             TEXT,
    web_url               TEXT,
    collection_id         INTEGER,
    subcollection_id      INTEGER,
    video_url             TEXT,
    original_video_path   TEXT,
    duration_seconds      REAL,
    last_position_seconds REAL NOT NULL DEFAULT 0,
    in_progress           INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (director_id) REFERENCES directors(id)
);

CREATE TABLE IF NOT EXISTS tv_shows (
    id                 INTEGER PRIMARY KEY,
    title              TEXT NOT NULL,
    genre              TEXT NOT NULL,
    year               INTEGER NOT NULL,
    watched            INTEGER NOT NULL DEFAULT 0,
    rating             REAL,
    cover_url          TEXT,
    web_url            TEXT,
    collection_id      INTEGER,
    subcollection_id   INTEGER,
    current_episode_id INTEGER
);

CREATE TABLE IF NOT EXISTS tv_seasons (
    id            INTEGER PRIMARY KEY,
    show_id       INTEGER NOT NULL,
    season_number INTEGER NOT NULL,
    title         TEXT NOT NULL DEFAULT '',
    overview      TEXT NOT NULL DEFAULT '',
    cover_url     TEXT,
    FOREIGN KEY (show_id) REFERENCES tv_shows(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tv_episodes (
    id                    INTEGER PRIMARY KEY,
    show_id               INTEGER NOT NULL,
    season_id             INTEGER NOT NULL,
    episode_number        INTEGER NOT NULL,
    title                 TEXT NOT NULL,
    rating                REAL,
    watched               INTEGER NOT NULL DEFAULT 0,
    preview_url           TEXT,
    web_url               TEXT,
    video_url             TEXT,
    original_video_path   TEXT,
    duration_seconds      REAL,
    last_position_seconds REAL NOT NULL DEFAULT 0,
    FOREIGN KEY (show_id) REFERENCES tv_shows(id) ON DELETE CASCADE,
    FOREIGN KEY (season_id) REFERENCES tv_seasons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS books (
    id                  INTEGER PRIMARY KEY,
    title               TEXT NOT NULL,
    author              TEXT NOT NULL,
    year                INTEGER NOT NULL,
    read                INTEGER NOT NULL DEFAULT 0,
    rating              REAL,
    cover_url           TEXT,
    web_url             TEXT,
    collection_id       INTEGER,
    subcollection_id    INTEGER,
    file_url            TEXT,
    original_file_path  TEXT,
    format              TEXT,
    total_pages         INTEGER NOT NULL DEFAULT 0,
    last_page           INTEGER NOT NULL DEFAULT 1,
    pages_manifest_json TEXT,
    in_progress         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS comics (
    id                INTEGER PRIMARY KEY,
    title             TEXT NOT NULL,
    author            TEXT NOT NULL,
    year              INTEGER NOT NULL,
    read              INTEGER NOT NULL DEFAULT 0,
    rating            REAL,
    cover_url         TEXT,
    web_url           TEXT,
    collection_id     INTEGER,
    subcollection_id  INTEGER,
    current_volume_id INTEGER
);

CREATE TABLE IF NOT EXISTS comic_volumes (
    id                  INTEGER PRIMARY KEY,
    series_id           INTEGER NOT NULL,
    volume_number       INTEGER NOT NULL,
    title               TEXT NOT NULL DEFAULT '',
    rating              REAL,
    read                INTEGER NOT NULL DEFAULT 0,
    cover_url           TEXT,
    web_url             TEXT,
    file_url            TEXT,
    original_file_path  TEXT,
    format              TEXT,
    total_pages         INTEGER NOT NULL DEFAULT 0,
    last_page           INTEGER NOT NULL DEFAULT 1,
    pages_manifest_json TEXT,
    FOREIGN KEY (series_id) REFERENCES comics(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS video_games (
    id               INTEGER PRIMARY KEY,
    title            TEXT NOT NULL,
    developer        TEXT NOT NULL,
    year             INTEGER NOT NULL,
    played           INTEGER NOT NULL DEFAULT 0,
    rating           REAL,
    cover_url        TEXT,
    web_url          TEXT,
    collection_id    INTEGER,
    subcollection_id INTEGER
);

CREATE TABLE IF NOT EXISTS music (
    id               INTEGER PRIMARY KEY,
    title            TEXT NOT NULL,
    artist           TEXT NOT NULL,
    year             INTEGER NOT NULL,
    listened         INTEGER NOT NULL DEFAULT 0,
    rating           REAL,
    cover_url        TEXT,
    web_url          TEXT,
    collection_id    INTEGER,
    subcollection_id INTEGER
);

CREATE TABLE IF NOT EXISTS _py_snapshots (
    source       TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    items_json   TEXT NOT NULL
);
"""


def ensure_cover_dirs():
    """Ensure dedicated covers/<category>/, videos/, comics_files/, and books_files/ directories exist."""
    for category in ALL_COVER_CATEGORIES:
        os.makedirs(os.path.join(COVERS_DIR, category), exist_ok=True)
    os.makedirs(os.path.join(VIDEOS_DIR, "tv_shows"), exist_ok=True)
    os.makedirs(os.path.join(VIDEOS_DIR, "movies"), exist_ok=True)
    os.makedirs(COMICS_FILES_DIR, exist_ok=True)
    os.makedirs(BOOKS_FILES_DIR, exist_ok=True)


def get_episode_video_dir(show_id, season_id):
    """Return and create the structured folder for a TV show season's episode videos."""
    path = os.path.join(VIDEOS_DIR, "tv_shows", f"show_{int(show_id)}", f"season_{int(season_id)}")
    os.makedirs(path, exist_ok=True)
    return path


def get_comic_volume_dir(series_id, folder_key):
    """Return and create the structured folder for a comic series volume's files and pages."""
    path = os.path.join(COMICS_FILES_DIR, f"series_{int(series_id)}", folder_key)
    os.makedirs(path, exist_ok=True)
    return path


def compute_comic_series_rating(conn, series_id):
    """Average rating across all rated volumes of a comic series (rounded to 1 decimal place)."""
    rows = conn.execute(
        "SELECT rating FROM comic_volumes WHERE series_id = ? AND rating IS NOT NULL",
        (series_id,),
    ).fetchall()
    if not rows:
        return None
    return round(sum(float(r[0]) for r in rows) / len(rows), 1)


def get_movie_video_dir(folder_key):
    """Return and create structured folder for a movie video: videos/movies/<folder_key>/."""
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "_", str(folder_key))
    path = os.path.join(VIDEOS_DIR, "movies", safe_key)
    os.makedirs(path, exist_ok=True)
    return path


def get_book_dir(folder_key):
    """Return and create structured folder for a book file: books_files/<folder_key>/."""
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "_", str(folder_key))
    path = os.path.join(BOOKS_FILES_DIR, safe_key)
    os.makedirs(path, exist_ok=True)
    return path


def compute_season_rating(conn, season_id):
    """Average rating of all rated episodes in a season (rounded to 1 decimal place)."""
    rows = conn.execute(
        "SELECT rating FROM tv_episodes WHERE season_id = ? AND rating IS NOT NULL",
        (season_id,),
    ).fetchall()
    if not rows:
        return None
    return round(sum(float(r[0]) for r in rows) / len(rows), 1)


def compute_tv_show_rating(conn, show_id):
    """Average rating across all rated seasons of a TV show (rounded to 1 decimal place)."""
    season_rows = conn.execute(
        "SELECT id FROM tv_seasons WHERE show_id = ?",
        (show_id,),
    ).fetchall()
    season_ratings = []
    for sr in season_rows:
        s_avg = compute_season_rating(conn, sr[0])
        if s_avg is not None:
            season_ratings.append(s_avg)
    if not season_ratings:
        return None
    return round(sum(season_ratings) / len(season_ratings), 1)


def validate_cover_url(val):
    """Validate optional cover_url values consistently across all categories."""
    if val is None or val == "":
        return None, None
    if not isinstance(val, str):
        return None, "cover_url must be a string."
    cleaned = val.strip()
    return (cleaned if cleaned else None), None


def validate_web_url(val):
    """Validate an optional active HTTP(S) web URL."""
    if val is None or val == "":
        return None, None
    if not isinstance(val, str):
        return None, "web_url must be a string."
    cleaned = val.strip()
    if not cleaned:
        return None, None
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None, "web_url must be an active http:// or https:// URL."
    return cleaned, None


def parse_collection_refs(conn, category, data):
    """Validate optional collection_id and subcollection_id for a category item."""
    col_id = data.get("collection_id")
    sub_id = data.get("subcollection_id")

    if col_id == "":
        col_id = None
    if sub_id == "":
        sub_id = None

    if col_id is not None:
        if not isinstance(col_id, int) or isinstance(col_id, bool):
            return None, None, "collection_id must be an integer."
        col_row = conn.execute(
            "SELECT id FROM collections WHERE id = ? AND category = ?",
            (col_id, category),
        ).fetchone()
        if col_row is None:
            return None, None, "Collection not found for this category."

    if sub_id is not None:
        if not isinstance(sub_id, int) or isinstance(sub_id, bool):
            return None, None, "subcollection_id must be an integer."
        sub_row = conn.execute(
            "SELECT collection_id FROM subcollections WHERE id = ?",
            (sub_id,),
        ).fetchone()
        if sub_row is None:
            return None, None, "Subcollection not found."
        if col_id is None:
            col_id = sub_row[0]
            col_check = conn.execute(
                "SELECT id FROM collections WHERE id = ? AND category = ?",
                (col_id, category),
            ).fetchone()
            if col_check is None:
                return None, None, "Subcollection does not belong to this category."
        elif sub_row[0] != col_id:
            return None, None, "Subcollection does not belong to the specified collection."

    if col_id is None:
        sub_id = None

    return col_id, sub_id, None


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
            "genre": m["genre"],
            "year": m["year"],
            "watched": bool(m.get("watched", False)),
            "rating": m.get("rating"),
            "cover_url": m.get("cover_url"),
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
                INSERT INTO movies (id, title, genre, year, director_id, watched, rating, cover_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    genre = excluded.genre,
                    year = excluded.year,
                    director_id = excluded.director_id,
                    watched = excluded.watched,
                    rating = excluded.rating,
                    cover_url = COALESCE(excluded.cover_url, movies.cover_url)
                """,
                (
                    m_id,
                    item["title"],
                    item["genre"],
                    item["year"],
                    director_ids[d_name],
                    int(item["watched"]),
                    item["rating"],
                    item["cover_url"],
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO movies (title, genre, year, director_id, watched, rating, cover_url)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    item["title"],
                    item["genre"],
                    item["year"],
                    director_ids[d_name],
                    int(item["watched"]),
                    item["rating"],
                    item["cover_url"],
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
        raw_rating = s.get("rating")
        item = {
            "id": s.get("id"),
            "title": s["title"],
            "genre": s["genre"],
            "year": s["year"],
            "watched": bool(s.get("watched", True)),
            "rating": float(raw_rating) if raw_rating is not None else None,
            "cover_url": s.get("cover_url"),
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
                INSERT INTO tv_shows (id, title, genre, year, watched, rating, cover_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    genre = excluded.genre,
                    year = excluded.year,
                    watched = excluded.watched,
                    rating = excluded.rating,
                    cover_url = COALESCE(excluded.cover_url, tv_shows.cover_url)
                """,
                (
                    s_id,
                    item["title"],
                    item["genre"],
                    item["year"],
                    int(item["watched"]),
                    item["rating"],
                    item["cover_url"],
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO tv_shows (title, genre, year, watched, rating, cover_url)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    item["title"],
                    item["genre"],
                    item["year"],
                    int(item["watched"]),
                    item["rating"],
                    item["cover_url"],
                ),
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
            "cover_url": b.get("cover_url"),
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
                INSERT INTO books (id, title, author, year, read, rating, cover_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    author = excluded.author,
                    year = excluded.year,
                    read = excluded.read,
                    rating = excluded.rating,
                    cover_url = COALESCE(excluded.cover_url, books.cover_url)
                """,
                (
                    b_id,
                    item["title"],
                    item["author"],
                    item["year"],
                    int(item["read"]),
                    item["rating"],
                    item["cover_url"],
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO books (title, author, year, read, rating, cover_url)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    item["title"],
                    item["author"],
                    item["year"],
                    int(item["read"]),
                    item["rating"],
                    item["cover_url"],
                ),
            )
            item["id"] = cur.lastrowid

    for old_key, old_item in prev_by_key.items():
        if old_key not in curr_by_key and old_item.get("id") is not None:
            conn.execute("DELETE FROM books WHERE id = ?", (old_item["id"],))

    _save_snapshot(conn, "books_data.py", current_hash, curr_by_key)


def _sync_media_category_from_py(conn, cfg):
    """Diff-sync a configured media category .py file into its SQLite table."""
    source_name = f"{cfg['py_module']}.py"
    py_path = os.path.join(BASE_DIR, source_name)
    if not os.path.exists(py_path):
        return

    current_hash = _file_sha256(py_path)
    prev_hash, prev_by_key = _load_snapshot(conn, source_name)
    if prev_hash == current_hash:
        return

    mod = importlib.import_module(cfg["py_module"])
    importlib.reload(mod)
    raw_items = getattr(mod, cfg["py_attr"], [])

    table = cfg["table"]
    creator_col = cfg["creator_field"]
    status_col = cfg["status_field"]

    curr_by_key = {}
    for idx, entry in enumerate(raw_items):
        rating_val = entry.get("rating")
        item = {
            "id": entry.get("id"),
            "title": entry["title"],
            creator_col: entry[creator_col],
            "year": int(entry["year"]),
            status_col: bool(entry.get(status_col, False)),
            "rating": float(rating_val) if rating_val is not None else None,
            "cover_url": entry.get("cover_url"),
        }
        key = str(item["id"]) if item["id"] is not None else f"auto:{idx}"
        curr_by_key[key] = item

    for key, item in curr_by_key.items():
        if prev_by_key.get(key) == item:
            continue

        item_id = item["id"]
        if item_id is not None:
            conn.execute(
                f"""
                INSERT INTO {table} (id, title, {creator_col}, year, {status_col}, rating, cover_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    {creator_col} = excluded.{creator_col},
                    year = excluded.year,
                    {status_col} = excluded.{status_col},
                    rating = excluded.rating,
                    cover_url = COALESCE(excluded.cover_url, {table}.cover_url)
                """,
                (
                    item_id,
                    item["title"],
                    item[creator_col],
                    item["year"],
                    int(item[status_col]),
                    item["rating"],
                    item["cover_url"],
                ),
            )
        else:
            cur = conn.execute(
                f"INSERT INTO {table} (title, {creator_col}, year, {status_col}, rating, cover_url)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    item["title"],
                    item[creator_col],
                    item["year"],
                    int(item[status_col]),
                    item["rating"],
                    item["cover_url"],
                ),
            )
            item["id"] = cur.lastrowid

    for old_key, old_item in prev_by_key.items():
        if old_key not in curr_by_key and old_item.get("id") is not None:
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (old_item["id"],))

    _save_snapshot(conn, source_name, current_hash, curr_by_key)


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


def _ensure_migrations(conn):
    """Ensure existing databases have all expected columns cleanly."""
    book_cols = {row[1] for row in conn.execute("PRAGMA table_info(books)").fetchall()}
    book_migrated = False
    if "read" not in book_cols:
        conn.execute("ALTER TABLE books ADD COLUMN read INTEGER NOT NULL DEFAULT 0")
        book_migrated = True
    if "rating" not in book_cols:
        conn.execute("ALTER TABLE books ADD COLUMN rating REAL")
        book_migrated = True
    if book_migrated:
        conn.execute("DELETE FROM _py_snapshots WHERE source = 'books_data.py'")

    tv_cols_info = conn.execute("PRAGMA table_info(tv_shows)").fetchall()
    tv_cols = {row[1]: row for row in tv_cols_info}
    if "watched" not in tv_cols:
        conn.execute("ALTER TABLE tv_shows ADD COLUMN watched INTEGER NOT NULL DEFAULT 1")
    if "current_episode_id" not in tv_cols:
        conn.execute("ALTER TABLE tv_shows ADD COLUMN current_episode_id INTEGER")

    # Migrate legacy tv_shows.rating NOT NULL constraint to nullable REAL preserving all rows
    rating_col = tv_cols.get("rating")
    if rating_col is not None and rating_col[3] == 1:
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript(
            """
            CREATE TABLE tv_shows_migrated (
                id                 INTEGER PRIMARY KEY,
                title              TEXT NOT NULL,
                genre              TEXT NOT NULL,
                year               INTEGER NOT NULL,
                watched            INTEGER NOT NULL DEFAULT 1,
                rating             REAL,
                cover_url          TEXT,
                collection_id      INTEGER,
                subcollection_id   INTEGER,
                current_episode_id INTEGER
            );
            INSERT INTO tv_shows_migrated
                (id, title, genre, year, watched, rating, cover_url, collection_id, subcollection_id, current_episode_id)
            SELECT
                id, title, genre, year,
                COALESCE(watched, 1), rating, cover_url, collection_id, subcollection_id, current_episode_id
            FROM tv_shows;
            DROP TABLE tv_shows;
            ALTER TABLE tv_shows_migrated RENAME TO tv_shows;
            """
        )
        conn.execute("PRAGMA foreign_keys = ON")

    for table in ALL_CATEGORIES:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "cover_url" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN cover_url TEXT")
        if "web_url" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN web_url TEXT")
        if "collection_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN collection_id INTEGER")
        if "subcollection_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN subcollection_id INTEGER")
        if table == "comics" and "current_volume_id" not in cols:
            conn.execute("ALTER TABLE comics ADD COLUMN current_volume_id INTEGER")
        elif table == "movies":
            for col_name, col_def in (
                ("genre", "TEXT NOT NULL DEFAULT 'Uncategorized'"),
                ("video_url", "TEXT"),
                ("original_video_path", "TEXT"),
                ("duration_seconds", "REAL"),
                ("last_position_seconds", "REAL NOT NULL DEFAULT 0"),
                ("in_progress", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE movies ADD COLUMN {col_name} {col_def}")
        elif table == "books":
            for col_name, col_def in (
                ("file_url", "TEXT"),
                ("original_file_path", "TEXT"),
                ("format", "TEXT"),
                ("total_pages", "INTEGER NOT NULL DEFAULT 0"),
                ("last_page", "INTEGER NOT NULL DEFAULT 1"),
                ("pages_manifest_json", "TEXT"),
                ("in_progress", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE books ADD COLUMN {col_name} {col_def}")

    for table in ("tv_episodes", "comic_volumes"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "web_url" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN web_url TEXT")

    # Clear stale comic reading stars left on finished/unstarted volumes
    conn.execute(
        """
        UPDATE comics
        SET current_volume_id = NULL
        WHERE current_volume_id IS NOT NULL
          AND (
            NOT EXISTS (
              SELECT 1 FROM comic_volumes AS v
              WHERE v.id = comics.current_volume_id AND v.series_id = comics.id
            )
            OR EXISTS (
              SELECT 1 FROM comic_volumes AS v
              WHERE v.id = comics.current_volume_id AND v.read = 1 AND v.last_page <= 1
            )
          )
        """
    )


def ensure_db(seed=True):
    """Create tables & cover dirs if missing and sync all .py data files."""
    ensure_cover_dirs()
    conn = sqlite3.connect(DATABASE)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _ensure_migrations(conn)

    if seed:
        _sync_movies_from_py(conn)
        _sync_tv_shows_from_py(conn)
        _sync_books_from_py(conn)
        for cfg in MEDIA_CATEGORIES:
            _sync_media_category_from_py(conn, cfg)

    conn.commit()
    conn.close()
