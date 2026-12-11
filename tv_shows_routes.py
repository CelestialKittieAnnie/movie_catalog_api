"""TV Shows REST endpoints for the Classical Media Organizer."""

from flask import Blueprint, jsonify, make_response, request
from db import (
    compute_tv_show_rating,
    get_db,
    parse_collection_refs,
    validate_cover_url,
    validate_web_url,
)
from media_storage import delete_cover_url, delete_tv_show_media

tv_shows_bp = Blueprint("tv_shows", __name__)


def tv_show_to_dict(row, db=None):
    """Serialize a sqlite3.Row from tv_shows with computed season-average rating."""
    conn = db if db is not None else get_db()
    show_id = row["id"]
    season_count = conn.execute(
        "SELECT COUNT(*) FROM tv_seasons WHERE show_id = ?", (show_id,)
    ).fetchone()[0]
    episode_count = conn.execute(
        "SELECT COUNT(*) FROM tv_episodes WHERE show_id = ?", (show_id,)
    ).fetchone()[0]
    cur_ep_id = row["current_episode_id"]
    current_ep = None
    if cur_ep_id is not None:
        ep_row = conn.execute(
            """
            SELECT e.id, e.season_id, e.episode_number, e.title, e.last_position_seconds,
                   s.season_number
            FROM tv_episodes AS e
            JOIN tv_seasons AS s ON e.season_id = s.id
            WHERE e.id = ? AND e.show_id = ?
            """,
            (cur_ep_id, show_id),
        ).fetchone()
        if ep_row:
            current_ep = {
                "id": ep_row["id"],
                "season_id": ep_row["season_id"],
                "season_number": ep_row["season_number"],
                "episode_number": ep_row["episode_number"],
                "title": ep_row["title"],
                "last_position_seconds": float(ep_row["last_position_seconds"] or 0.0),
            }
    return {
        "id": show_id,
        "title": row["title"],
        "genre": row["genre"],
        "year": row["year"],
        "watched": bool(row["watched"]),
        "rating": compute_tv_show_rating(conn, show_id),
        "cover_url": row["cover_url"],
        "web_url": row["web_url"],
        "collection_id": row["collection_id"],
        "subcollection_id": row["subcollection_id"],
        "current_episode_id": current_ep["id"] if current_ep else None,
        "current_episode": current_ep,
        "season_count": season_count,
        "episode_count": episode_count,
    }


def validate_tv_show(data):
    """Validate a full TV show payload (POST / PUT); show rating is auto-computed from seasons."""
    if not isinstance(data, dict):
        return (None, "Request body must be a JSON object.")

    title = data.get("title")
    genre = data.get("genre")
    year = data.get("year")
    watched = data.get("watched", False)
    if watched is None:
        watched = False
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))

    if not isinstance(title, str) or not title.strip():
        return (None, "Title is required and must be a non-empty string.")

    if not isinstance(genre, str) or not genre.strip():
        return (None, "Genre is required and must be a non-empty string.")

    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return (None, "Year is required and must be an integer.")

    if not isinstance(watched, bool):
        return (None, "Watched must be a boolean.")

    if cover_err:
        return (None, cover_err)
    if web_err:
        return (None, web_err)

    clean_data = {
        "title": title.strip(),
        "genre": genre.strip(),
        "year": year,
        "watched": watched,
        "cover_url": cover_url,
        "web_url": web_url,
    }
    return (clean_data, None)


@tv_shows_bp.route("/tv_shows", methods=["GET"])
def list_tv_shows():
    """
    Get all TV shows
    ---
    tags:
      - TV Shows
    parameters:
      - name: title
        in: query
        type: string
        required: false
        description: Filter TV shows by title (case-insensitive substring)
      - name: genre
        in: query
        type: string
        required: false
        description: Filter TV shows by genre (case-insensitive substring)
    responses:
      200:
        description: A list of TV shows
        schema:
          type: array
          items:
            type: object
            properties:
              id:
                type: integer
              title:
                type: string
              genre:
                type: string
              year:
                type: integer
              rating:
                type: number
    """
    db = get_db()
    clauses = []
    params = []

    title = request.args.get("title")
    genre = request.args.get("genre")

    if title:
        clauses.append("LOWER(title) LIKE ?")
        params.append(f"%{title.strip().lower()}%")

    if genre:
        clauses.append("LOWER(genre) LIKE ?")
        params.append(f"%{genre.strip().lower()}%")

    if request.args.get("ungrouped") == "true":
        clauses.append("collection_id IS NULL")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.execute(
        f"SELECT * FROM tv_shows {where} ORDER BY id ASC",
        params,
    ).fetchall()

    return jsonify([tv_show_to_dict(r) for r in rows]), 200


@tv_shows_bp.route("/tv_shows", methods=["POST"])
def create_tv_show():
    """
    Create a new TV show
    ---
    tags:
      - TV Shows
    consumes:
      - application/json
    parameters:
      - in: body
        name: body
        required: true
        schema:
          type: object
          required:
            - title
            - genre
            - year
          properties:
            title:
              type: string
            genre:
              type: string
            year:
              type: integer
    responses:
      201:
        description: TV show created
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            genre:
              type: string
            year:
              type: integer
            rating:
              type: number
      400:
        description: Bad Request
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
    """
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    clean, error = validate_tv_show(data)
    if error:
        return jsonify({"error": "Bad Request", "message": error}), 400

    db = get_db()
    col_id, sub_id, ref_err = parse_collection_refs(db, "tv_shows", data)
    if ref_err:
        return jsonify({"error": "Bad Request", "message": ref_err}), 400
    cur = db.execute(
        "INSERT INTO tv_shows (title, genre, year, watched, rating, cover_url, web_url, collection_id, subcollection_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            clean["title"],
            clean["genre"],
            clean["year"],
            int(clean["watched"]),
            None,
            clean["cover_url"],
            clean["web_url"],
            col_id,
            sub_id,
        ),
    )
    db.commit()
    row = db.execute(
        "SELECT * FROM tv_shows WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return jsonify(tv_show_to_dict(row)), 201


@tv_shows_bp.route("/tv_shows/<int:show_id>", methods=["GET"])
def get_tv_show(show_id):
    """
    Get a TV show by ID
    ---
    tags:
      - TV Shows
    parameters:
      - in: path
        name: show_id
        type: integer
        required: true
        description: The ID of the TV show to retrieve
    responses:
      200:
        description: A single TV show
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            genre:
              type: string
            year:
              type: integer
            rating:
              type: number
      404:
        description: TV show not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
    """
    row = get_db().execute(
        "SELECT * FROM tv_shows WHERE id = ?", (show_id,)
    ).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404
    return jsonify(tv_show_to_dict(row)), 200


@tv_shows_bp.route("/tv_shows/<int:show_id>", methods=["PUT"])
def update_tv_show(show_id):
    """
    Replace a TV show by ID
    ---
    tags:
      - TV Shows
    parameters:
      - in: path
        name: show_id
        type: integer
        required: true
        description: The ID of the TV show to update
      - in: body
        name: body
        required: true
        schema:
          type: object
          required:
            - title
            - genre
            - year
          properties:
            title:
              type: string
            genre:
              type: string
            year:
              type: integer
    responses:
      200:
        description: The updated TV show
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            genre:
              type: string
            year:
              type: integer
            rating:
              type: number
      400:
        description: Validation error
      404:
        description: TV show not found
    """
    db = get_db()
    existing = db.execute(
        "SELECT * FROM tv_shows WHERE id = ?", (show_id,)
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404

    data = request.get_json(silent=True)
    if data is None:
        data = {}
    clean, error = validate_tv_show(data)
    if error:
        return jsonify({"error": "Bad Request", "message": error}), 400

    if "collection_id" in data or "subcollection_id" in data:
        col_id, sub_id, ref_err = parse_collection_refs(db, "tv_shows", data)
        if ref_err:
            return jsonify({"error": "Bad Request", "message": ref_err}), 400
        db.execute(
            "UPDATE tv_shows SET title = ?, genre = ?, year = ?, watched = ?, rating = NULL, cover_url = ?, web_url = ?, collection_id = ?, subcollection_id = ? WHERE id = ?",
            (
                clean["title"],
                clean["genre"],
                clean["year"],
                int(clean["watched"]),
                clean["cover_url"],
                clean["web_url"],
                col_id,
                sub_id,
                show_id,
            ),
        )
    else:
        db.execute(
            "UPDATE tv_shows SET title = ?, genre = ?, year = ?, watched = ?, rating = NULL, cover_url = ?, web_url = ? WHERE id = ?",
            (
                clean["title"],
                clean["genre"],
                clean["year"],
                int(clean["watched"]),
                clean["cover_url"],
                clean["web_url"],
                show_id,
            ),
        )
    db.commit()
    row = db.execute("SELECT * FROM tv_shows WHERE id = ?", (show_id,)).fetchone()
    return jsonify(tv_show_to_dict(row)), 200


@tv_shows_bp.route("/tv_shows/<int:show_id>", methods=["PATCH"])
def patch_tv_show(show_id):
    """
    Partially update a TV show by ID
    ---
    tags:
      - TV Shows
    parameters:
      - in: path
        name: show_id
        type: integer
        required: true
        description: The ID of the TV show to update
      - in: body
        name: body
        required: true
        schema:
          type: object
          properties:
            title:
              type: string
            genre:
              type: string
            year:
              type: integer
            rating:
              type: number
    responses:
      200:
        description: The updated TV show
      400:
        description: Validation error
      404:
        description: TV show not found
    """
    db = get_db()
    existing = db.execute(
        "SELECT * FROM tv_shows WHERE id = ?", (show_id,)
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404

    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON body required."}), 400

    updates = []
    values = []

    if "title" in data:
        title = data["title"]
        if not isinstance(title, str) or not title.strip():
            return jsonify({"error": "Bad Request", "message": "Title must be a non-empty string."}), 400
        updates.append("title = ?")
        values.append(title.strip())

    if "genre" in data:
        genre = data["genre"]
        if not isinstance(genre, str) or not genre.strip():
            return jsonify({"error": "Bad Request", "message": "Genre must be a non-empty string."}), 400
        updates.append("genre = ?")
        values.append(genre.strip())

    if "year" in data:
        year = data["year"]
        if year is None or not isinstance(year, int) or isinstance(year, bool):
            return jsonify({"error": "Bad Request", "message": "Year must be an integer."}), 400
        updates.append("year = ?")
        values.append(year)

    if "watched" in data:
        watched = data["watched"]
        if not isinstance(watched, bool):
            return jsonify({"error": "Bad Request", "message": "Watched must be a boolean."}), 400
        updates.append("watched = ?")
        values.append(int(watched))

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

    if "collection_id" in data or "subcollection_id" in data:
        merged = {
            "collection_id": data.get("collection_id", existing["collection_id"]),
            "subcollection_id": data.get("subcollection_id", existing["subcollection_id"] if "collection_id" not in data else None),
        }
        col_id, sub_id, ref_err = parse_collection_refs(db, "tv_shows", merged)
        if ref_err:
            return jsonify({"error": "Bad Request", "message": ref_err}), 400
        updates.extend(["collection_id = ?", "subcollection_id = ?"])
        values.extend([col_id, sub_id])

    if not updates:
        return jsonify({"error": "Bad Request", "message": "No valid fields provided to update."}), 400

    values.append(show_id)
    db.execute(f"UPDATE tv_shows SET {', '.join(updates)} WHERE id = ?", values)
    db.commit()
    row = db.execute("SELECT * FROM tv_shows WHERE id = ?", (show_id,)).fetchone()
    return jsonify(tv_show_to_dict(row)), 200


@tv_shows_bp.route("/tv_shows/<int:show_id>", methods=["DELETE"])
def delete_tv_show(show_id):
    """
    Delete a TV show by ID
    ---
    tags:
      - TV Shows
    parameters:
      - in: path
        name: show_id
        type: integer
        required: true
        description: The ID of the TV show to delete
    responses:
      204:
        description: TV show deleted successfully
      404:
        description: TV show not found
    """
    db = get_db()
    existing = db.execute(
        "SELECT cover_url FROM tv_shows WHERE id = ?", (show_id,)
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404

    for row in db.execute(
        "SELECT cover_url FROM tv_seasons WHERE show_id = ?", (show_id,)
    ).fetchall():
        delete_cover_url(row["cover_url"])
    for row in db.execute(
        "SELECT preview_url FROM tv_episodes WHERE show_id = ?", (show_id,)
    ).fetchall():
        delete_cover_url(row["preview_url"])
    delete_tv_show_media(show_id, existing["cover_url"])
    cur = db.execute("DELETE FROM tv_shows WHERE id = ?", (show_id,))
    db.commit()
    return make_response("", 204)
