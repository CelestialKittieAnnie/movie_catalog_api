"""Collections and subcollections REST APIs and dedicated page routes for all 7 categories."""

from flask import Blueprint, jsonify, make_response, request, send_from_directory
from db import (
    ALL_CATEGORIES,
    BASE_DIR,
    compute_comic_series_rating,
    compute_tv_show_rating,
    get_db,
    validate_cover_url,
)
from tv_shows_routes import tv_show_to_dict
from comic_volumes_routes import _series_to_dict as comic_series_to_dict
from media_storage import delete_cover_url, serialize_book_row, serialize_movie_row

collections_bp = Blueprint("collections", __name__)

_BOOL_FIELDS = {
    "movies": ("watched",),
    "tv_shows": ("watched",),
    "books": ("read",),
    "comics": ("read",),
    "video_games": ("played",),
    "music": ("listened",),
}


def _fetch_category_items(db, category, extra_where="", params=()):
    """Fetch and serialize items for any of the 7 categories consistently."""
    if category not in ALL_CATEGORIES:
        return []

    if category == "movies":
        where = f"WHERE {extra_where}" if extra_where else ""
        rows = db.execute(
            f"""
            SELECT m.*, d.name AS director
            FROM movies AS m
            LEFT JOIN directors AS d ON m.director_id = d.id
            {where}
            ORDER BY m.rating DESC, m.title ASC
            """,
            params,
        ).fetchall()
    else:
        where = f"WHERE {extra_where}" if extra_where else ""
        rows = db.execute(
            f"SELECT * FROM {category} {where} ORDER BY id ASC",
            params,
        ).fetchall()

    if category == "movies":
        return [serialize_movie_row(r) for r in rows]
    if category == "books":
        return [serialize_book_row(r) for r in rows]
    if category == "tv_shows":
        return [tv_show_to_dict(r, db=db) for r in rows]
    if category == "comics":
        return [comic_series_to_dict(db, r) for r in rows]

    bool_cols = _BOOL_FIELDS.get(category, ())
    items = []
    for row in rows:
        item = dict(row)
        for col in bool_cols:
            item[col] = bool(item[col])
        items.append(item)
    return items


def _validate_item_ids(raw_ids):
    if raw_ids is None:
        return None, None
    if not isinstance(raw_ids, list):
        return None, "item_ids must be a list of integers."
    cleaned = []
    for val in raw_ids:
        if not isinstance(val, int) or isinstance(val, bool):
            return None, "Every item_id must be an integer."
        if val not in cleaned:
            cleaned.append(val)
    return cleaned, None


def _average_rating_for_category(db, category, item_rows):
    """Compute average rating across rated items (using child rollups for tv_shows and comics)."""
    if category == "tv_shows":
        ratings = []
        for r in item_rows:
            s_rating = compute_tv_show_rating(db, r["id"])
            if s_rating is not None:
                ratings.append(float(s_rating))
    elif category == "comics":
        ratings = []
        for r in item_rows:
            c_rating = compute_comic_series_rating(db, r["id"])
            if c_rating is not None:
                ratings.append(float(c_rating))
    else:
        ratings = [float(r["rating"]) for r in item_rows if r["rating"] is not None]
    if not ratings:
        return None
    return round(sum(ratings) / len(ratings), 1)


def _collection_to_dict(db, row):
    cat = row["category"]
    col_id = row["id"]
    item_rows = db.execute(
        f"SELECT id, rating FROM {cat} WHERE collection_id = ? ORDER BY id ASC",
        (col_id,),
    ).fetchall()
    sub_count = db.execute(
        "SELECT COUNT(*) FROM subcollections WHERE collection_id = ?",
        (col_id,),
    ).fetchone()[0]
    return {
        "id": col_id,
        "category": cat,
        "title": row["title"],
        "overview": row["overview"] or "",
        "cover_url": row["cover_url"],
        "rating": _average_rating_for_category(db, cat, item_rows),
        "item_count": len(item_rows),
        "subcollection_count": sub_count,
        "item_ids": [r["id"] for r in item_rows],
    }


def _subcollection_to_dict(db, category, row):
    sub_id = row["id"]
    item_rows = db.execute(
        f"SELECT id, rating FROM {category} WHERE subcollection_id = ? ORDER BY id ASC",
        (sub_id,),
    ).fetchall()
    return {
        "id": sub_id,
        "collection_id": row["collection_id"],
        "title": row["title"],
        "overview": row["overview"] or "",
        "cover_url": row["cover_url"],
        "rating": _average_rating_for_category(db, category, item_rows),
        "item_count": len(item_rows),
        "item_ids": [r["id"] for r in item_rows],
    }


def _assign_collection_items(db, category, collection_id, item_ids):
    """Sync collection_id membership without losing subcollection_id for retained items."""
    if item_ids is None:
        return
    if item_ids:
        placeholders = ",".join("?" for _ in item_ids)
        db.execute(
            f"UPDATE {category} SET collection_id = NULL, subcollection_id = NULL"
            f" WHERE collection_id = ? AND id NOT IN ({placeholders})",
            [collection_id, *item_ids],
        )
        db.execute(
            f"UPDATE {category} SET subcollection_id = CASE WHEN collection_id IS NOT ? THEN NULL ELSE subcollection_id END, "
            f"collection_id = ? WHERE id IN ({placeholders})",
            [collection_id, collection_id, *item_ids],
        )
    else:
        db.execute(
            f"UPDATE {category} SET collection_id = NULL, subcollection_id = NULL"
            " WHERE collection_id = ?",
            (collection_id,),
        )


def _assign_subcollection_items(db, category, collection_id, sub_id, item_ids):
    """Sync subcollection_id membership among items belonging to the parent collection."""
    if item_ids is None:
        return
    if item_ids:
        placeholders = ",".join("?" for _ in item_ids)
        db.execute(
            f"UPDATE {category} SET subcollection_id = NULL"
            f" WHERE subcollection_id = ? AND id NOT IN ({placeholders})",
            [sub_id, *item_ids],
        )
        db.execute(
            f"UPDATE {category} SET subcollection_id = ?"
            f" WHERE collection_id = ? AND id IN ({placeholders})",
            [sub_id, collection_id, *item_ids],
        )
    else:
        db.execute(
            f"UPDATE {category} SET subcollection_id = NULL WHERE subcollection_id = ?",
            (sub_id,),
        )


@collections_bp.route("/collections/<int:collection_id>", methods=["GET"])
def collection_page(collection_id):
    row = get_db().execute(
        "SELECT id FROM collections WHERE id = ?", (collection_id,)
    ).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Collection not found"}), 404
    return send_from_directory(BASE_DIR, "collection.html")


@collections_bp.route("/collections/<int:collection_id>/subcollections/<int:sub_id>", methods=["GET"])
def subcollection_page(collection_id, sub_id):
    row = get_db().execute(
        "SELECT id FROM subcollections WHERE id = ? AND collection_id = ?",
        (sub_id, collection_id),
    ).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Subcollection not found"}), 404
    return send_from_directory(BASE_DIR, "collection.html")


@collections_bp.route("/api/collections", methods=["GET"])
def list_collections():
    """
    List collections (optionally filtered by category)
    ---
    tags:
      - Collections
    parameters:
      - name: category
        in: query
        type: string
        required: false
        description: Filter collections by category
    responses:
      200:
        description: List of collections
    """
    db = get_db()
    category = request.args.get("category")
    if category:
        if category not in ALL_CATEGORIES:
            return jsonify({"error": "Bad Request", "message": "Unknown category."}), 400
        rows = db.execute(
            "SELECT * FROM collections WHERE category = ? ORDER BY id ASC", (category,)
        ).fetchall()
    else:
        rows = db.execute("SELECT * FROM collections ORDER BY id ASC").fetchall()
    return jsonify([_collection_to_dict(db, r) for r in rows]), 200


@collections_bp.route("/api/collections", methods=["POST"])
def create_collection():
    """
    Create a new collection in a category and optionally assign items
    ---
    tags:
      - Collections
    consumes:
      - application/json
    responses:
      201:
        description: Collection created
      400:
        description: Validation error
    """
    data = request.get_json(silent=True) or {}
    category = data.get("category")
    title = data.get("title")
    overview = data.get("overview", "")
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    item_ids, ids_err = _validate_item_ids(data.get("item_ids"))

    if category not in ALL_CATEGORIES:
        return jsonify({"error": "Bad Request", "message": "Valid category is required."}), 400
    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a non-empty string."}), 400
    if not isinstance(overview, str):
        return jsonify({"error": "Bad Request", "message": "Overview must be a string."}), 400
    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400
    if ids_err:
        return jsonify({"error": "Bad Request", "message": ids_err}), 400

    db = get_db()
    cur = db.execute(
        "INSERT INTO collections (category, title, overview, cover_url) VALUES (?, ?, ?, ?)",
        (category, title.strip(), overview.strip(), cover_url),
    )
    col_id = cur.lastrowid
    if item_ids:
        _assign_collection_items(db, category, col_id, item_ids)
    db.commit()

    row = db.execute("SELECT * FROM collections WHERE id = ?", (col_id,)).fetchone()
    return jsonify(_collection_to_dict(db, row)), 201


@collections_bp.route("/api/collections/<int:collection_id>", methods=["GET"])
def get_collection_detail(collection_id):
    """
    Get a collection with its subcollections, items, and available ungrouped items
    ---
    tags:
      - Collections
    parameters:
      - name: collection_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: Collection detail
      404:
        description: Collection not found
    """
    db = get_db()
    row = db.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Collection not found"}), 404

    category = row["category"]
    sub_rows = db.execute(
        "SELECT * FROM subcollections WHERE collection_id = ? ORDER BY id ASC",
        (collection_id,),
    ).fetchall()
    subcollections = [_subcollection_to_dict(db, category, sr) for sr in sub_rows]

    col_alias = "m.collection_id" if category == "movies" else "collection_id"
    items = _fetch_category_items(db, category, f"{col_alias} = ?", (collection_id,))
    available_items = _fetch_category_items(db, category, f"{col_alias} IS NULL", ())

    return jsonify({
        "collection": _collection_to_dict(db, row),
        "subcollections": subcollections,
        "items": items,
        "available_items": available_items,
    }), 200


@collections_bp.route("/api/collections/<int:collection_id>", methods=["PUT"])
def update_collection(collection_id):
    """
    Update a collection's details and/or assigned items
    ---
    tags:
      - Collections
    responses:
      200:
        description: Updated collection
      400:
        description: Validation error
      404:
        description: Collection not found
    """
    db = get_db()
    existing = db.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Collection not found"}), 404

    data = request.get_json(silent=True) or {}
    title = data.get("title")
    overview = data.get("overview", existing["overview"])
    cover_url, cover_err = validate_cover_url(
        data["cover_url"] if "cover_url" in data else existing["cover_url"]
    )
    item_ids, ids_err = _validate_item_ids(data.get("item_ids"))

    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a non-empty string."}), 400
    if not isinstance(overview, str):
        return jsonify({"error": "Bad Request", "message": "Overview must be a string."}), 400
    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400
    if ids_err:
        return jsonify({"error": "Bad Request", "message": ids_err}), 400

    db.execute(
        "UPDATE collections SET title = ?, overview = ?, cover_url = ? WHERE id = ?",
        (title.strip(), overview.strip(), cover_url, collection_id),
    )
    if "item_ids" in data:
        _assign_collection_items(db, existing["category"], collection_id, item_ids)
    db.commit()

    row = db.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
    return jsonify(_collection_to_dict(db, row)), 200


@collections_bp.route("/api/collections/<int:collection_id>", methods=["DELETE"])
def delete_collection(collection_id):
    """
    Delete a collection (items remain intact and return to ungrouped)
    ---
    tags:
      - Collections
    responses:
      204:
        description: Collection deleted
      404:
        description: Collection not found
    """
    db = get_db()
    existing = db.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Collection not found"}), 404

    cat = existing["category"]
    for row in db.execute(
        "SELECT cover_url FROM subcollections WHERE collection_id = ?",
        (collection_id,),
    ).fetchall():
        delete_cover_url(row["cover_url"])
    delete_cover_url(existing["cover_url"])
    db.execute(
        f"UPDATE {cat} SET collection_id = NULL, subcollection_id = NULL WHERE collection_id = ?",
        (collection_id,),
    )
    db.execute("DELETE FROM subcollections WHERE collection_id = ?", (collection_id,))
    db.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
    db.commit()
    return make_response("", 204)


@collections_bp.route("/api/collections/<int:collection_id>/subcollections", methods=["POST"])
def create_subcollection(collection_id):
    """
    Create a subcollection inside a collection and assign collection items to it
    ---
    tags:
      - Collections
    responses:
      201:
        description: Subcollection created
      400:
        description: Validation error
      404:
        description: Parent collection not found
    """
    db = get_db()
    col_row = db.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
    if col_row is None:
        return jsonify({"error": "Not Found", "message": "Collection not found"}), 404

    data = request.get_json(silent=True) or {}
    title = data.get("title")
    overview = data.get("overview", "")
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    item_ids, ids_err = _validate_item_ids(data.get("item_ids"))

    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a non-empty string."}), 400
    if not isinstance(overview, str):
        return jsonify({"error": "Bad Request", "message": "Overview must be a string."}), 400
    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400
    if ids_err:
        return jsonify({"error": "Bad Request", "message": ids_err}), 400

    cur = db.execute(
        "INSERT INTO subcollections (collection_id, title, overview, cover_url) VALUES (?, ?, ?, ?)",
        (collection_id, title.strip(), overview.strip(), cover_url),
    )
    sub_id = cur.lastrowid
    if item_ids:
        _assign_subcollection_items(db, col_row["category"], collection_id, sub_id, item_ids)
    db.commit()

    sub_row = db.execute("SELECT * FROM subcollections WHERE id = ?", (sub_id,)).fetchone()
    return jsonify(_subcollection_to_dict(db, col_row["category"], sub_row)), 201


@collections_bp.route("/api/subcollections/<int:sub_id>", methods=["GET"])
def get_subcollection_detail(sub_id):
    """
    Get subcollection details, its items, and parent collection items
    ---
    tags:
      - Collections
    responses:
      200:
        description: Subcollection detail
      404:
        description: Subcollection not found
    """
    db = get_db()
    sub_row = db.execute("SELECT * FROM subcollections WHERE id = ?", (sub_id,)).fetchone()
    if sub_row is None:
        return jsonify({"error": "Not Found", "message": "Subcollection not found"}), 404

    delete_cover_url(sub_row["cover_url"])
    col_row = db.execute(
        "SELECT * FROM collections WHERE id = ?", (sub_row["collection_id"],)
    ).fetchone()
    category = col_row["category"]

    sub_alias = "m.subcollection_id" if category == "movies" else "subcollection_id"
    col_alias = "m.collection_id" if category == "movies" else "collection_id"

    items = _fetch_category_items(db, category, f"{sub_alias} = ?", (sub_id,))
    collection_items = _fetch_category_items(db, category, f"{col_alias} = ?", (col_row["id"],))

    return jsonify({
        "collection": _collection_to_dict(db, col_row),
        "subcollection": _subcollection_to_dict(db, category, sub_row),
        "items": items,
        "collection_items": collection_items,
    }), 200


@collections_bp.route("/api/subcollections/<int:sub_id>", methods=["PUT"])
def update_subcollection(sub_id):
    """
    Update a subcollection's details and/or assigned items
    ---
    tags:
      - Collections
    responses:
      200:
        description: Updated subcollection
      400:
        description: Validation error
      404:
        description: Subcollection not found
    """
    db = get_db()
    sub_row = db.execute("SELECT * FROM subcollections WHERE id = ?", (sub_id,)).fetchone()
    if sub_row is None:
        return jsonify({"error": "Not Found", "message": "Subcollection not found"}), 404

    col_row = db.execute(
        "SELECT * FROM collections WHERE id = ?", (sub_row["collection_id"],)
    ).fetchone()
    category = col_row["category"]

    data = request.get_json(silent=True) or {}
    title = data.get("title")
    overview = data.get("overview", sub_row["overview"])
    cover_url, cover_err = validate_cover_url(
        data["cover_url"] if "cover_url" in data else sub_row["cover_url"]
    )
    item_ids, ids_err = _validate_item_ids(data.get("item_ids"))

    if not isinstance(title, str) or not title.strip():
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a non-empty string."}), 400
    if not isinstance(overview, str):
        return jsonify({"error": "Bad Request", "message": "Overview must be a string."}), 400
    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400
    if ids_err:
        return jsonify({"error": "Bad Request", "message": ids_err}), 400

    db.execute(
        "UPDATE subcollections SET title = ?, overview = ?, cover_url = ? WHERE id = ?",
        (title.strip(), overview.strip(), cover_url, sub_id),
    )
    if "item_ids" in data:
        _assign_subcollection_items(db, category, col_row["id"], sub_id, item_ids)
    db.commit()

    updated = db.execute("SELECT * FROM subcollections WHERE id = ?", (sub_id,)).fetchone()
    return jsonify(_subcollection_to_dict(db, category, updated)), 200


@collections_bp.route("/api/subcollections/<int:sub_id>", methods=["DELETE"])
def delete_subcollection(sub_id):
    """
    Delete a subcollection (items remain inside the parent collection)
    ---
    tags:
      - Collections
    responses:
      204:
        description: Subcollection deleted
      404:
        description: Subcollection not found
    """
    db = get_db()
    sub_row = db.execute("SELECT * FROM subcollections WHERE id = ?", (sub_id,)).fetchone()
    if sub_row is None:
        return jsonify({"error": "Not Found", "message": "Subcollection not found"}), 404

    col_row = db.execute(
        "SELECT category FROM collections WHERE id = ?", (sub_row["collection_id"],)
    ).fetchone()
    if col_row:
        db.execute(
            f"UPDATE {col_row['category']} SET subcollection_id = NULL WHERE subcollection_id = ?",
            (sub_id,),
        )
    db.execute("DELETE FROM subcollections WHERE id = ?", (sub_id,))
    db.commit()
    return make_response("", 204)
