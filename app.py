import json
import ipaddress
import re
import socket
import ssl
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import uuid
from flask import Flask, jsonify, send_from_directory, request, make_response, Response, stream_with_context
from flasgger import Swagger
from werkzeug.utils import secure_filename
from db import (
    ALL_COVER_CATEGORIES,
    COVERS_DIR,
    close_db,
    ensure_db,
    get_db,
    parse_collection_refs,
    validate_cover_url,
    validate_web_url,
)
from tv_shows_routes import tv_shows_bp
from tv_seasons_routes import tv_seasons_bp
from comic_volumes_routes import comic_volumes_bp
from movie_book_media_routes import movie_book_media_bp
from media_routes import register_media_blueprints
from collections_routes import collections_bp
from media_storage import (
    delete_book_media,
    delete_movie_media,
    is_direct_media_url,
    serialize_book_row,
    serialize_movie_row,
    validate_media_url,
)
import os

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["SWAGGER"] = {
    "title": "Classical Media Organizer API",
    "uiversion": 3,
}
swagger = Swagger(app)
app.register_blueprint(tv_shows_bp)
app.register_blueprint(tv_seasons_bp)
app.register_blueprint(comic_volumes_bp)
app.register_blueprint(movie_book_media_bp)
register_media_blueprints(app)
app.register_blueprint(collections_bp)
app.teardown_appcontext(close_db)
ensure_db(seed=True)


def _is_public_remote_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        addresses = socket.getaddrinfo(
            parsed.hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except (socket.gaierror, ValueError):
        return False
    return bool(addresses) and all(
        ipaddress.ip_address(info[4][0]).is_global for info in addresses
    )


@app.route("/api/media_proxy", methods=["GET"])
def proxy_direct_media():
    """Stream direct media through bounded byte-range chunks."""
    media_url = request.args.get("url")
    if not is_direct_media_url(media_url) or not _is_public_remote_url(media_url):
        return jsonify({"error": "Bad Request", "message": "A direct http(s) media URL is required."}), 400

    range_header = request.headers.get("Range")
    match = urllib.parse.urlsplit(media_url)
    if not match.scheme:
        return jsonify({"error": "Bad Request", "message": "A direct http(s) media URL is required."}), 400

    chunk_size = 8 * 1024 * 1024
    upstream_range = range_header
    if range_header == "bytes=0-0":
        upstream_range = "bytes=0-1048575"
    elif range_header:
        range_match = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if range_match:
            start_s, end_s = range_match.groups()
            if start_s:
                start = int(start_s)
                end = int(end_s) if end_s else start + chunk_size - 1
                end = min(end, start + chunk_size - 1)
                upstream_range = f"bytes={start}-{end}"

    headers = {
        "Accept-Encoding": "identity",
        "User-Agent": "ClassicalMediaOrganizer/1.0",
    }
    if upstream_range:
        headers["Range"] = upstream_range

    try:
        ssl_context = ssl.create_default_context()
        system_cert_path = "/etc/ssl/cert.pem"
        if os.path.exists(system_cert_path):
            ssl_context.load_verify_locations(system_cert_path)
        upstream = urllib.request.urlopen(
            urllib.request.Request(media_url, headers=headers),
            timeout=30,
            context=ssl_context,
        )
    except urllib.error.HTTPError as exc:
        return jsonify({"error": "Bad Gateway", "message": f"Media server returned HTTP {exc.code}."}), 502
    except (urllib.error.URLError, TimeoutError) as exc:
        return jsonify({"error": "Bad Gateway", "message": f"Media server could not be reached: {exc.reason if hasattr(exc, 'reason') else exc}"}), 502

    content_type = upstream.headers.get("Content-Type") or "application/octet-stream"
    content_length = upstream.headers.get("Content-Length")
    content_range = upstream.headers.get("Content-Range")

    def stream():
        try:
            while True:
                chunk = upstream.read(256 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            upstream.close()

    resp = Response(
        stream_with_context(stream()),
        status=upstream.status,
        mimetype=content_type,
        direct_passthrough=True,
    )
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Cache-Control"] = "public, max-age=3600"
    if content_length:
        resp.headers["Content-Length"] = content_length
    if content_range:
        resp.headers["Content-Range"] = content_range
    return resp


def resolve_director(conn, director_id=None, director_name=None):
    """Resolve an existing director_id or look up/insert a director by name."""
    if director_id is not None:
        row = conn.execute("SELECT name FROM directors WHERE id = ?", (director_id,)).fetchone()
        return director_id, (row["name"] if row else None)
    clean_dir = director_name.strip()
    existing = conn.execute(
        "SELECT id, name FROM directors WHERE LOWER(name) = LOWER(?)",
        (clean_dir,),
    ).fetchone()
    if existing:
        return existing["id"], existing["name"]
    cur = conn.execute("INSERT INTO directors (name) VALUES (?)", (clean_dir,))
    return cur.lastrowid, clean_dir


def fetch_movie_dict(conn, movie_id):
    """Fetch a single movie joined with its director name."""
    row = conn.execute(
        """
        SELECT m.*, d.name AS director
        FROM movies AS m
        LEFT JOIN directors AS d ON m.director_id = d.id
        WHERE m.id = ?
        """,
        (movie_id,),
    ).fetchone()
    if row is None:
        return None
    return serialize_movie_row(row)


def book_to_dict(row):
    """Serialize a sqlite3.Row from books into a JSON-ready dict."""
    return serialize_book_row(row)


def _validate_movie_media_fields(data):
    video_url, vid_err = validate_media_url(data.get("video_url"), "/videos/", "video_url")
    if vid_err:
        return None, None, None, vid_err
    original_video_path = data.get("original_video_path")
    if original_video_path is not None and not isinstance(original_video_path, str):
        return None, None, None, "original_video_path must be a string."
    duration_seconds = data.get("duration_seconds")
    if duration_seconds is not None and (
        not isinstance(duration_seconds, (int, float)) or isinstance(duration_seconds, bool)
    ):
        return None, None, None, "duration_seconds must be a number if provided."
    if not video_url:
        original_video_path = None
        duration_seconds = None
    return (
        video_url,
        original_video_path,
        round(float(duration_seconds), 2) if duration_seconds is not None else None,
        None,
    )


def validate_book(data):
    """Validate a full book payload (POST / PUT)."""
    if not isinstance(data, dict):
        return None, "Request body must be a JSON object."
    title = data.get("title")
    author = data.get("author")
    year = data.get("year")
    read = data.get("read", False)
    rating = data.get("rating")
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))
    has_file_fields = ("file_url" in data) or ("pages" in data)
    file_url, file_err = validate_media_url(data.get("file_url"), "/books_files/", "file_url")
    original_file_path = data.get("original_file_path")
    fmt = data.get("format")
    total_pages = data.get("total_pages", 0)
    pages = data.get("pages")

    if not isinstance(title, str) or not title.strip():
        return None, "Title is required and must be a string."
    if not isinstance(author, str) or not author.strip():
        return None, "Author is required and must be a string."
    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return None, "Year is required and must be an integer."
    if not isinstance(read, bool):
        return None, "Read must be a boolean."
    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return None, "Rating must be a number if provided."
    if cover_err:
        return None, cover_err
    if web_err:
        return None, web_err
    if file_err:
        return None, file_err
    if original_file_path is not None and not isinstance(original_file_path, str):
        return None, "original_file_path must be a string."
    if fmt is not None and not isinstance(fmt, str):
        return None, "format must be a string."
    if total_pages is None:
        total_pages = 0
    if not isinstance(total_pages, int) or isinstance(total_pages, bool) or total_pages < 0:
        return None, "total_pages must be a non-negative integer."
    if pages is not None and not isinstance(pages, list):
        return None, "pages must be a list."

    pages_manifest_json = None
    if pages is not None:
        total_pages = len(pages)
        pages_manifest_json = json.dumps(pages)

    clean = {
        "title": title.strip(),
        "author": author.strip(),
        "year": year,
        "read": read,
        "rating": float(rating) if rating is not None else None,
        "cover_url": cover_url,
        "web_url": web_url,
        "has_file_fields": has_file_fields,
        "file_url": file_url,
        "original_file_path": original_file_path if file_url else None,
        "format": fmt.strip().upper() if (file_url and fmt) else None,
        "total_pages": total_pages if file_url else 0,
        "pages_manifest_json": pages_manifest_json if file_url else None,
    }
    return clean, None


@app.after_request
def add_no_cache_headers(response):
    if (
        response.status_code != 206
        and not request.path.startswith("/videos/")
        and not request.path.startswith("/comics_files/")
        and not request.path.startswith("/books_files/")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/covers/<category>", methods=["POST"])
def upload_cover(category):
    """
    Upload cover art for any catalog category
    ---
    tags:
      - Covers
    consumes:
      - multipart/form-data
    parameters:
      - name: category
        in: path
        type: string
        required: true
      - name: cover
        in: formData
        type: file
        required: true
    responses:
      201:
        description: Cover uploaded
      400:
        description: Invalid file
      404:
        description: Unknown category
    """
    if category not in ALL_COVER_CATEGORIES:
        return jsonify({"error": "Not Found", "message": "Unknown media category."}), 404

    uploaded = request.files.get("cover") or request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "Bad Request", "message": "No image file provided."}), 400

    safe_name = secure_filename(uploaded.filename)
    _, ext = os.path.splitext(safe_name)
    if not safe_name or ext.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        return jsonify({"error": "Bad Request", "message": "File must be a valid image (.png, .jpg, .jpeg, .webp, .gif, .avif)."}), 400

    target_dir = os.path.join(COVERS_DIR, category)
    os.makedirs(target_dir, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex[:12]}_{safe_name}"
    uploaded.save(os.path.join(target_dir, stored_name))
    return jsonify({"cover_url": f"/covers/{category}/{stored_name}"}), 201


@app.route("/covers/<category>/<path:filename>", methods=["GET"])
def serve_cover(category, filename):
    if category not in ALL_COVER_CATEGORIES:
        return jsonify({"error": "Not Found", "message": "Unknown media category."}), 404
    return send_from_directory(os.path.join(COVERS_DIR, category), filename)

@app.route("/movies", methods=["GET"])
def get_movies():
    """
    Get all movies
    ---
    tags:
      - Movies
    parameters:
      - name: title
        in: query
        type: string
        required: false
        description: Filter movies by title
      - name: director
        in: query
        type: string
        required: false
        description: Filter movies by director name
      - name: genre
        in: query
        type: string
        required: false
        description: Filter movies by genre
      - name: year
        in: query
        type: integer
        required: false
        description: Filter movies by release year
      - name: watched
        in: query
        type: boolean
        required: false
        description: Filter movies by watched status (true or false)
      - name: min_rating
        in: query
        type: number
        required: false
        description: Filter movies by minimum rating (0.0 to 10.0)
    responses:
      200:
        description: A list of movies
        schema:
          type: array
          items:
            type: object
            properties:
              id:
                type: integer
              title:
                type: string
              director:
                type: string
              genre:
                type: string
              year:
                type: integer
              watched:
                type: boolean
              rating:
                type: number
        examples:
          application/json:
            - id: 1
              title: "The Lord of the Rings: The Fellowship of the Ring"
              director: "Peter Jackson"
              genre: "Fantasy"
              year: 2001
              watched: true
              rating: 8.8
   """
    db = get_db()
    raw_min = request.args.get("min_rating")
    director_filter = request.args.get("director")
    genre_filter = request.args.get("genre")

    clauses = []
    params = []

    if raw_min is not None:
        try:
            min_rating = float(raw_min)
        except ValueError:
            return jsonify({"error": "Bad Request", "message": "min_rating must be a number."}), 400

        if min_rating < 0.0 or min_rating > 10.0:
            return jsonify({"error": "Bad Request", "message": "min_rating must be between 0.0 and 10.0."}), 400

        clauses.append("m.rating >= ?")
        params.append(min_rating)

    if director_filter:
        clauses.append("LOWER(d.name) LIKE ?")
        params.append(f"%{director_filter.strip().lower()}%")

    if genre_filter:
        clauses.append("LOWER(m.genre) LIKE ?")
        params.append(f"%{genre_filter.strip().lower()}%")

    if request.args.get("ungrouped") == "true":
        clauses.append("m.collection_id IS NULL")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cursor = db.execute(
        f"""
        SELECT m.*, d.name AS director
        FROM movies AS m
        LEFT JOIN directors AS d ON m.director_id = d.id
        {where}
        ORDER BY m.rating DESC, m.title ASC
        """,
        params,
    )

    rows = cursor.fetchall()
    return jsonify([serialize_movie_row(row) for row in rows]), 200


@app.route("/movies/<int:movie_id>", methods=["GET"])
def get_movie(movie_id):
    """
    Get Movie by ID
    ---
    tags:
      - Movies
    parameters:
      - name: movie_id
        in: path
        type: integer
        required: true
        description: The ID of the movie to retrieve
    responses:
      200:
        description: A specific movie
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
        examples:
          application/json:
            id: 1
            title: "The Lord of the Rings: The Fellowship of the Ring"
            director: "Peter Jackson"
            year: 2001
            watched: true
            rating: 8.8
      404:
        description: Movie not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Movie not found"
   """
    db = get_db()
    movie = fetch_movie_dict(db, movie_id)

    if movie is None:
        return jsonify({"error": "Movie not found"}), 404

    return jsonify(movie)

@app.route("/movies/<int:movie_id>/full", methods=["GET"])
def get_movie_full(movie_id):
    db = get_db()
    row = db.execute(
        """
        SELECT
          m.id,
          m.title,
          m.year,
          m.watched,
          m.rating,
          d.id   AS director_id,
          d.name AS director_name
        FROM movies AS m
        JOIN directors AS d ON m.director_id = d.id
        WHERE m.id = ?
        """,
        (movie_id,),
    ).fetchone()

    if row is None:
        return jsonify({"error": "Movie not found"}), 404

    movie = {
        "id": row["id"],
        "title": row["title"],
        "year": row["year"],
        "watched": bool(row["watched"]),
        "rating": row["rating"],
        "director": {
            "id": row["director_id"],
            "name": row["director_name"],
        },
    }
    return jsonify(movie)

@app.route("/directors/<int:director_id>/movies", methods=["GET"])
def get_director_movies(director_id):
    db = get_db()

    director = db.execute(
        "SELECT id FROM directors WHERE id = ?",
        (director_id,),
    ).fetchone()

    if director is None:
        return jsonify({"error": "Director not found"}), 404

    rows = db.execute(
        "SELECT * FROM movies WHERE director_id = ?",
        (director_id,),
    ).fetchall()

    movies = []
    for row in rows:
        movie = dict(row)
        movie["watched"] = bool(movie["watched"])
        movies.append(movie)

    return jsonify(movies), 200

@app.route("/movies", methods=["POST"])
def create_movie():
    """
    Create a new movie
    ---
    tags:
      - Movies
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - director
            - genre
            - year
            - watched
          properties:
            title:
              type: string
            director:
              type: string
            genre:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
    responses:
      201:
        description: The created movie
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            director:
              type: string
            genre:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
        examples:
          application/json:
            id: 4
            title: "Inception"
            director: "Christopher Nolan"
            year: 2010
            watched: false
            rating: 8.8
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Rating must be a number if provided."
   """
    data = request.get_json() or {}

    title = data.get("title")
    year = data.get("year")
    director_id = data.get("director_id")
    director_name = data.get("director")
    genre = data.get("genre")
    rating = data.get("rating")
    watched = data.get("watched", False)
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))

    if not title or not isinstance(title, str):
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a string."}), 400

    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return jsonify({"error": "Bad Request", "message": "Year is required and must be an integer."}), 400

    if director_id is not None:
        if not isinstance(director_id, int) or isinstance(director_id, bool):
            return jsonify({"error": "Bad Request", "message": "director_id must be an integer."}), 400
    elif not director_name or not isinstance(director_name, str) or not director_name.strip():
        return jsonify({"error": "Bad Request", "message": "director_id (integer) or director (string) is required."}), 400

    if not isinstance(genre, str) or not genre.strip():
        return jsonify({"error": "Bad Request", "message": "Genre is required and must be a string."}), 400

    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return jsonify({"error": "Bad Request", "message": "Rating must be a number if provided."}), 400

    if not isinstance(watched, bool):
        return jsonify({"error": "Bad Request", "message": "Watched must be a boolean."}), 400

    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400
    if web_err:
        return jsonify({"error": "Bad Request", "message": web_err}), 400

    video_url, orig_video_path, dur_seconds, vid_err = _validate_movie_media_fields(data)
    if vid_err:
        return jsonify({"error": "Bad Request", "message": vid_err}), 400

    conn = get_db()
    col_id, sub_id, ref_err = parse_collection_refs(conn, "movies", data)
    if ref_err:
        return jsonify({"error": "Bad Request", "message": ref_err}), 400
    director_id, _ = resolve_director(conn, director_id=director_id, director_name=director_name)

    try:
        cursor = conn.execute(
            "INSERT INTO movies (title, genre, year, director_id, watched, rating, cover_url, web_url, collection_id, subcollection_id,"
            " video_url, original_video_path, duration_seconds, last_position_seconds, in_progress)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)",
            (
                title.strip(),
                genre.strip(),
                year,
                director_id,
                int(watched),
                rating,
                cover_url,
                web_url,
                col_id,
                sub_id,
                video_url,
                orig_video_path,
                dur_seconds,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        return (
            jsonify({
                "error": "Conflict",
                "message": "Movie violates a database constraint (duplicate or invalid director)."
            }),
            409,
        )

    return jsonify(fetch_movie_dict(conn, cursor.lastrowid)), 201

@app.route("/movies/<int:movie_id>", methods=["PATCH"])
def patch_movie(movie_id):
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON body required."}), 400

    updates = []
    values = []

    if "title" in data:
        title = data["title"]
        if not title or not isinstance(title, str):
            return jsonify({"error": "Bad Request", "message": "Title must be a non-empty string."}), 400
        updates.append("title = ?")
        values.append(title)

    if "year" in data:
        year = data["year"]
        if not isinstance(year, int) or isinstance(year, bool):
            return jsonify({"error": "Bad Request", "message": "Year must be an integer."}), 400
        updates.append("year = ?")
        values.append(year)

    if "director_id" in data:
        director_id = data["director_id"]
        if not isinstance(director_id, int) or isinstance(director_id, bool):
            return jsonify({"error": "Bad Request", "message": "director_id must be an integer."}), 400
        updates.append("director_id = ?")
        values.append(director_id)

    if "genre" in data:
        genre = data["genre"]
        if not isinstance(genre, str) or not genre.strip():
            return jsonify({"error": "Bad Request", "message": "Genre must be a non-empty string."}), 400
        updates.append("genre = ?")
        values.append(genre.strip())

    db = get_db()

    if "watched" in data:
        watched = data["watched"]
        if not isinstance(watched, bool):
            return jsonify({"error": "Bad Request", "message": "Watched must be a boolean."}), 400
        updates.append("watched = ?")
        values.append(int(watched))
        if watched:
            updates.extend(["in_progress = ?", "last_position_seconds = ?"])
            values.extend([0, 0.0])

    if "rating" in data:
        rating = data["rating"]
        if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
            return jsonify({"error": "Bad Request", "message": "Rating must be a number."}), 400
        updates.append("rating = ?")
        values.append(rating)

    if "cover_url" in data:
        cover_url, cover_err = validate_cover_url(data["cover_url"])
        if cover_err:
            return jsonify({"error": "Bad Request", "message": cover_err}), 400
        updates.append("cover_url = ?")
        values.append(cover_url)

    if "web_url" in data:
        web_url, web_err = validate_web_url(data["web_url"])
        if web_err:
            return jsonify({"error": "Bad Request", "message": web_err}), 400
        updates.append("web_url = ?")
        values.append(web_url)

    if "video_url" in data:
        video_url, orig_video_path, dur_seconds, vid_err = _validate_movie_media_fields(data)
        if vid_err:
            return jsonify({"error": "Bad Request", "message": vid_err}), 400
        updates.extend([
            "video_url = ?",
            "original_video_path = ?",
            "duration_seconds = ?",
            "last_position_seconds = ?",
            "in_progress = ?",
        ])
        values.extend([video_url, orig_video_path, dur_seconds, 0.0, 0])

    if "collection_id" in data or "subcollection_id" in data:
        existing_row = db.execute("SELECT collection_id, subcollection_id FROM movies WHERE id = ?", (movie_id,)).fetchone()
        if existing_row is None:
            return jsonify({"error": "Movie not found"}), 404
        merged = {
            "collection_id": data.get("collection_id", existing_row["collection_id"]),
            "subcollection_id": data.get("subcollection_id", existing_row["subcollection_id"] if "collection_id" not in data else None),
        }
        col_id, sub_id, ref_err = parse_collection_refs(db, "movies", merged)
        if ref_err:
            return jsonify({"error": "Bad Request", "message": ref_err}), 400
        updates.extend(["collection_id = ?", "subcollection_id = ?"])
        values.extend([col_id, sub_id])

    if "director" in data and "director_id" not in data:
        d_name = data["director"]
        if not isinstance(d_name, str) or not d_name.strip():
            return jsonify({"error": "Bad Request", "message": "Director must be a non-empty string."}), 400
        resolved_id, _ = resolve_director(db, director_name=d_name)
        updates.append("director_id = ?")
        values.append(resolved_id)

    if not updates:
        return jsonify({"error": "Bad Request", "message": "No valid fields provided to update."}), 400

    values.append(movie_id)
    query = f"UPDATE movies SET {', '.join(updates)} WHERE id = ?"
    try:
        cursor = db.execute(query, values)
        db.commit()
    except sqlite3.IntegrityError:
        return jsonify({
            "error": "Conflict",
            "message": "Movie violates a database constraint."
        }), 409
    except sqlite3.OperationalError:
        return jsonify({
            "error": "Internal Server Error",
            "message": "A database error occurred."
        }), 500

    if cursor.rowcount == 0:
        return jsonify({"error": "Movie not found"}), 404

    return jsonify(fetch_movie_dict(db, movie_id)), 200

@app.route("/movies/<int:movie_id>", methods=["PUT"])
def update_movie(movie_id):
    """
    Update a movie by ID
    ---
    tags:
      - Movies
    parameters:
      - name: movie_id
        in: path
        type: integer
        required: true
        description: The ID of the movie to update
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - director
            - year
            - watched
          properties:
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
    responses:
      200:
        description: The updated movie
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
        examples:
          application/json:
            id: 1
            title: "Inception"
            director: "Christopher Nolan"
            year: 2010
            watched: true
            rating: 8.8
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Title is required and must be a string."
      404:
        description: Movie not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Movie not found"
   """
    db = get_db()
    existing = db.execute(
        "SELECT id, watched, video_url, original_video_path, duration_seconds, last_position_seconds, in_progress"
        " FROM movies WHERE id = ?",
        (movie_id,),
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Movie not found"}), 404

    data = request.get_json(silent=True) or {}

    title = data.get("title")
    director = data.get("director")
    genre = data.get("genre")
    director_id = data.get("director_id")
    year = data.get("year")
    watched = data.get("watched")
    rating = data.get("rating")
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))

    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a string."}), 400

    if director_id is not None:
        if not isinstance(director_id, int) or isinstance(director_id, bool):
            return jsonify({"error": "Bad Request", "message": "director_id must be an integer."}), 400
    elif not isinstance(director, str) or not director.strip():
        return jsonify({"error": "Bad Request", "message": "Director is required and must be a string."}), 400

    if not isinstance(genre, str) or not genre.strip():
        return jsonify({"error": "Bad Request", "message": "Genre is required and must be a string."}), 400

    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return jsonify({"error": "Bad Request", "message": "Year is required and must be an integer."}), 400

    if watched is None or not isinstance(watched, bool):
        return jsonify({"error": "Bad Request", "message": "Watched is required and must be a boolean."}), 400

    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return jsonify({"error": "Bad Request", "message": "Rating must be a number if provided."}), 400

    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400
    if web_err:
        return jsonify({"error": "Bad Request", "message": web_err}), 400

    col_id, sub_id, ref_err = (None, None, None)
    if "collection_id" in data or "subcollection_id" in data:
        col_id, sub_id, ref_err = parse_collection_refs(db, "movies", data)
        if ref_err:
            return jsonify({"error": "Bad Request", "message": ref_err}), 400

    resolved_dir_id, _ = resolve_director(db, director_id=director_id, director_name=director)

    if "video_url" in data:
        video_url, orig_video_path, dur_seconds, vid_err = _validate_movie_media_fields(data)
        if vid_err:
            return jsonify({"error": "Bad Request", "message": vid_err}), 400
        video_changed = (video_url != existing["video_url"])
    else:
        video_url = existing["video_url"]
        orig_video_path = existing["original_video_path"]
        dur_seconds = existing["duration_seconds"]
        video_changed = False

    if video_changed or watched:
        new_last_pos = 0.0
        new_in_prog = 0
    else:
        new_last_pos = float(existing["last_position_seconds"] or 0)
        new_in_prog = int(bool(existing["in_progress"]))

    try:
        if "collection_id" in data or "subcollection_id" in data:
            db.execute(
                "UPDATE movies SET title = ?, genre = ?, year = ?, director_id = ?, watched = ?, rating = ?, cover_url = ?, web_url = ?,"
                " collection_id = ?, subcollection_id = ?, video_url = ?, original_video_path = ?, duration_seconds = ?,"
                " last_position_seconds = ?, in_progress = ? WHERE id = ?",
                (
                    title.strip(),
                    genre.strip(),
                    year,
                    resolved_dir_id,
                    int(watched),
                    rating,
                    cover_url,
                    web_url,
                    col_id,
                    sub_id,
                    video_url,
                    orig_video_path,
                    dur_seconds,
                    new_last_pos,
                    new_in_prog,
                    movie_id,
                ),
            )
        else:
            db.execute(
                "UPDATE movies SET title = ?, genre = ?, year = ?, director_id = ?, watched = ?, rating = ?, cover_url = ?, web_url = ?,"
                " video_url = ?, original_video_path = ?, duration_seconds = ?, last_position_seconds = ?, in_progress = ?"
                " WHERE id = ?",
                (
                    title.strip(),
                    genre.strip(),
                    year,
                    resolved_dir_id,
                    int(watched),
                    rating,
                    cover_url,
                    web_url,
                    video_url,
                    orig_video_path,
                    dur_seconds,
                    new_last_pos,
                    new_in_prog,
                    movie_id,
                ),
            )
        db.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Conflict", "message": "Movie violates a database constraint."}), 409

    return jsonify(fetch_movie_dict(db, movie_id)), 200

@app.route("/movies/<int:movie_id>", methods=["DELETE"])
def delete_movie(movie_id):
    """
    Delete a movie by ID
    ---
    tags:
      - Movies
    parameters:
      - name: movie_id
        in: path
        type: integer
        required: true
        description: The ID of the movie to delete
    responses:
      204:
        description: Movie deleted successfully (no content returned)
      404:
        description: Movie not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Movie not found"
   """
    db = get_db()
    existing = db.execute(
        "SELECT video_url, cover_url FROM movies WHERE id = ?", (movie_id,)
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Movie not found"}), 404

    delete_movie_media(existing["video_url"], existing["cover_url"])
    cursor = db.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
    db.commit()

    return "", 204

@app.route("/add")
def add_movie_page():
    return send_from_directory(BASE_DIR, "add_movie.html")

@app.route("/books", methods=["GET"])
def get_books():
    """
    Get all books
    ---
    tags:
      - Books
    parameters:
      - name: title
        in: query
        type: string
        required: false
        description: Filter books by title
      - name: author
        in: query
        type: string
        required: false
        description: Filter books by author name
      - name: year
        in: query
        type: integer
        required: false
        description: Filter books by publication year
    responses:
      200:
        description: A list of books
        schema:
          type: array
          items:
            type: object
            properties:
              id:
                type: integer
              title:
                type: string
              author:
                type: string
              year:
                type: integer
        examples:
          application/json:
            - id: 1
              title: "Book 1"
              author: "Anna Ferrell"
              year: 2026
   """
    db = get_db()
    clauses = []
    params = []

    title = request.args.get("title")
    author = request.args.get("author")
    year = request.args.get("year")

    if title:
        clauses.append("LOWER(title) LIKE ?")
        params.append(f"%{title.strip().lower()}%")

    if author:
        clauses.append("LOWER(author) LIKE ?")
        params.append(f"%{author.strip().lower()}%")

    if year is not None and year != "":
        try:
            year_int = int(year)
        except ValueError:
            return jsonify({"error": "Bad Request", "message": "year must be an integer."}), 400
        clauses.append("year = ?")
        params.append(year_int)

    if request.args.get("ungrouped") == "true":
        clauses.append("collection_id IS NULL")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.execute(f"SELECT * FROM books {where} ORDER BY id ASC", params).fetchall()
    return jsonify([book_to_dict(r) for r in rows]), 200

@app.route("/books/<int:book_id>", methods=["GET"])
def get_book(book_id):
    """
    Get a specific book by ID
    ---
    tags:
      - Books
    parameters:
      - name: book_id
        in: path
        type: integer
        required: true
        description: The ID of the book to retrieve
    responses:
      200:
        description: The requested book
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            author:
              type: string
            year:
              type: integer
        examples:
          application/json:
            id: 1
            title: "Book 1"
            author: "Anna Ferrell"
            year: 2026
      404:
        description: Book not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Book not found"
   """
    row = get_db().execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Book not found"}), 404
    return jsonify(book_to_dict(row)), 200

@app.route("/books", methods=["POST"])
def create_book():

    """
    Create a new book
    ---
    tags:
      - Books
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - author
            - year
          properties:
            title:
              type: string
            author:
              type: string
            year:
              type: integer
    responses:
      201:
        description: The created book
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            author:
              type: string
            year:
              type: integer
        examples:
          application/json:
            id: 4
            title: "My New Book"
            author: "Anna Ferrell"
            year: 2026
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Title is required and must be a string."
   """
    data = request.get_json(silent=True) or {}
    clean, err = validate_book(data)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400

    db = get_db()
    col_id, sub_id, ref_err = parse_collection_refs(db, "books", data)
    if ref_err:
        return jsonify({"error": "Bad Request", "message": ref_err}), 400
    cur = db.execute(
        "INSERT INTO books (title, author, year, read, rating, cover_url, web_url, collection_id, subcollection_id,"
        " file_url, original_file_path, format, total_pages, last_page, pages_manifest_json, in_progress)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 0)",
        (
            clean["title"],
            clean["author"],
            clean["year"],
            int(clean["read"]),
            clean["rating"],
            clean["cover_url"],
            clean["web_url"],
            col_id,
            sub_id,
            clean["file_url"],
            clean["original_file_path"],
            clean["format"],
            clean["total_pages"],
            clean["pages_manifest_json"],
        ),
    )
    db.commit()
    row = db.execute("SELECT * FROM books WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(book_to_dict(row)), 201

@app.route("/books/<int:book_id>", methods=["PUT"])
def update_book(book_id):
    """
    Update a book by ID
    ---
    tags:
      - Books
    parameters:
      - name: book_id
        in: path
        type: integer
        required: true
        description: The ID of the book to update
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - author
            - year
          properties:
            title:
              type: string
            author:
              type: string
            year:
              type: integer
    responses:
      200:
        description: The updated book
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            author:
              type: string
            year:
              type: integer
        examples:
          application/json:
            id: 1
            title: "Updated Book Title"
            author: "Anna Ferrell"
            year: 2026
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Year is required and must be a number."
      404:
        description: Book not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Book not found"
   """
    db = get_db()
    existing = db.execute(
        "SELECT id, read, file_url, original_file_path, format, total_pages, last_page, pages_manifest_json, in_progress"
        " FROM books WHERE id = ?",
        (book_id,),
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Book not found"}), 404

    data = request.get_json(silent=True) or {}
    clean, err = validate_book(data)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400

    if clean["has_file_fields"]:
        file_url = clean["file_url"]
        orig_file_path = clean["original_file_path"]
        fmt = clean["format"]
        total_pages = clean["total_pages"]
        manifest_json = clean["pages_manifest_json"] if clean["pages_manifest_json"] is not None else (
            existing["pages_manifest_json"] if file_url == existing["file_url"] else None
        )
        file_changed = (file_url != existing["file_url"])
    else:
        file_url = existing["file_url"]
        orig_file_path = existing["original_file_path"]
        fmt = existing["format"]
        total_pages = existing["total_pages"]
        manifest_json = existing["pages_manifest_json"]
        file_changed = False

    if file_changed or clean["read"]:
        new_last_page = 1
        new_in_prog = 0
    else:
        new_last_page = int(existing["last_page"] or 1)
        new_in_prog = int(bool(existing["in_progress"]))

    if "collection_id" in data or "subcollection_id" in data:
        col_id, sub_id, ref_err = parse_collection_refs(db, "books", data)
        if ref_err:
            return jsonify({"error": "Bad Request", "message": ref_err}), 400
        db.execute(
            "UPDATE books SET title = ?, author = ?, year = ?, read = ?, rating = ?, cover_url = ?, web_url = ?,"
            " collection_id = ?, subcollection_id = ?, file_url = ?, original_file_path = ?, format = ?,"
            " total_pages = ?, last_page = ?, pages_manifest_json = ?, in_progress = ? WHERE id = ?",
            (
                clean["title"],
                clean["author"],
                clean["year"],
                int(clean["read"]),
                clean["rating"],
                clean["cover_url"],
                clean["web_url"],
                col_id,
                sub_id,
                file_url,
                orig_file_path,
                fmt,
                total_pages,
                new_last_page,
                manifest_json,
                new_in_prog,
                book_id,
            ),
        )
    else:
        db.execute(
            "UPDATE books SET title = ?, author = ?, year = ?, read = ?, rating = ?, cover_url = ?, web_url = ?,"
            " file_url = ?, original_file_path = ?, format = ?, total_pages = ?, last_page = ?,"
            " pages_manifest_json = ?, in_progress = ? WHERE id = ?",
            (
                clean["title"],
                clean["author"],
                clean["year"],
                int(clean["read"]),
                clean["rating"],
                clean["cover_url"],
                clean["web_url"],
                file_url,
                orig_file_path,
                fmt,
                total_pages,
                new_last_page,
                manifest_json,
                new_in_prog,
                book_id,
            ),
        )
    db.commit()
    row = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    return jsonify(book_to_dict(row)), 200

@app.route("/books/<int:book_id>", methods=["DELETE"])
def delete_book(book_id):
    """
    Delete a book by ID
    ---
    tags:
      - Books
    parameters:
      - name: book_id
        in: path
        type: integer
        required: true
        description: The ID of the book to delete
    responses:
      204:
        description: Book deleted successfully (no content returned)
      404:
        description: Book not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Book not found"
   """
    db = get_db()
    existing = db.execute(
        "SELECT file_url, cover_url FROM books WHERE id = ?", (book_id,)
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Book not found"}), 404

    delete_book_media(existing["file_url"], existing["cover_url"])
    cur = db.execute("DELETE FROM books WHERE id = ?", (book_id,))
    db.commit()
    return make_response("", 204)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    print(f"Starting Flask on http://127.0.0.1:{port} ...")
    app.run(debug=True, port=port)