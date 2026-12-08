"""TV Shows REST endpoints integrated as a dedicated section of the Media Catalog API."""

from flask import Blueprint, jsonify, make_response, request
from db import get_db

tv_shows_bp = Blueprint("tv_shows", __name__)


def tv_show_to_dict(row):
    """Serialize a sqlite3.Row from tv_shows into JSON-ready dict."""
    return {
        "id": row["id"],
        "title": row["title"],
        "genre": row["genre"],
        "year": row["year"],
        "rating": row["rating"],
    }


def validate_tv_show(data):
    """Validate a full TV show payload (POST / PUT)."""
    if not isinstance(data, dict):
        return (None, "Request body must be a JSON object.")

    title = data.get("title")
    genre = data.get("genre")
    year = data.get("year")
    rating = data.get("rating")

    if not isinstance(title, str) or not title.strip():
        return (None, "Title is required and must be a non-empty string.")

    if not isinstance(genre, str) or not genre.strip():
        return (None, "Genre is required and must be a non-empty string.")

    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return (None, "Year is required and must be an integer.")

    if rating is None or not isinstance(rating, (int, float)) or isinstance(rating, bool):
        return (None, "Rating is required and must be a number.")

    clean_data = {
        "title": title.strip(),
        "genre": genre.strip(),
        "year": year,
        "rating": float(rating),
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
            - rating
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
    cur = db.execute(
        "INSERT INTO tv_shows (title, genre, year, rating) VALUES (?, ?, ?, ?)",
        (clean["title"], clean["genre"], clean["year"], clean["rating"]),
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
            - rating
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

    db.execute(
        "UPDATE tv_shows SET title = ?, genre = ?, year = ?, rating = ? WHERE id = ?",
        (clean["title"], clean["genre"], clean["year"], clean["rating"], show_id),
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

    if "rating" in data:
        rating = data["rating"]
        if rating is None or not isinstance(rating, (int, float)) or isinstance(rating, bool):
            return jsonify({"error": "Bad Request", "message": "Rating must be a number."}), 400
        updates.append("rating = ?")
        values.append(float(rating))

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
    cur = db.execute("DELETE FROM tv_shows WHERE id = ?", (show_id,))
    db.commit()
    if cur.rowcount == 0:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404
    return make_response("", 204)
