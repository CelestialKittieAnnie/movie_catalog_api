"""Parameterized REST & Swagger endpoints for Comics, Video Games, and Music."""

from flask import Blueprint, jsonify, make_response, request
from db import (
    MEDIA_CATEGORIES,
    compute_comic_series_rating,
    get_db,
    parse_collection_refs,
    validate_cover_url,
    validate_web_url,
)
from media_storage import delete_comic_volume_media, delete_cover_url


def _row_to_dict(row, creator_col, status_col, table=None, db=None):
    base = {
        "id": row["id"],
        "title": row["title"],
        creator_col: row[creator_col],
        "year": row["year"],
        status_col: bool(row[status_col]),
        "rating": row["rating"],
        "cover_url": row["cover_url"],
        "web_url": row["web_url"],
        "collection_id": row["collection_id"],
        "subcollection_id": row["subcollection_id"],
    }
    if table == "comics":
        conn = db if db is not None else get_db()
        series_id = row["id"]
        vol_count = conn.execute(
            "SELECT COUNT(*) FROM comic_volumes WHERE series_id = ?", (series_id,)
        ).fetchone()[0]
        total_pages = conn.execute(
            "SELECT COALESCE(SUM(total_pages), 0) FROM comic_volumes WHERE series_id = ?", (series_id,)
        ).fetchone()[0]
        cur_vol_id = row["current_volume_id"]
        cur_vol = None
        if cur_vol_id is not None:
            vrow = conn.execute(
                "SELECT id, volume_number, title, last_page, total_pages FROM comic_volumes WHERE id = ? AND series_id = ?",
                (cur_vol_id, series_id),
            ).fetchone()
            if vrow:
                cur_vol = {
                    "id": vrow["id"],
                    "volume_number": vrow["volume_number"],
                    "title": vrow["title"] or f"Volume {vrow['volume_number']}",
                    "last_page": int(vrow["last_page"] or 1),
                    "total_pages": int(vrow["total_pages"] or 0),
                }
        base["rating"] = compute_comic_series_rating(conn, series_id)
        base["volume_count"] = vol_count
        base["total_pages"] = int(total_pages or 0)
        base["current_volume_id"] = cur_vol["id"] if cur_vol else None
        base["current_volume"] = cur_vol
    return base


def _validate_full(data, creator_col, status_col, is_container=False):
    if not isinstance(data, dict):
        return None, "Request body must be a JSON object."

    title = data.get("title")
    creator = data.get(creator_col)
    year = data.get("year")
    status = data.get(status_col, False)
    if status is None:
        status = False
    rating = None if is_container else data.get("rating")
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))

    if not isinstance(title, str) or not title.strip():
        return None, "Title is required and must be a non-empty string."

    if not isinstance(creator, str) or not creator.strip():
        return None, f"{creator_col.capitalize()} is required and must be a non-empty string."

    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return None, "Year is required and must be an integer."

    if not isinstance(status, bool):
        return None, f"{status_col.capitalize()} must be a boolean."

    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return None, "Rating must be a number if provided."

    if cover_err:
        return None, cover_err
    if web_err:
        return None, web_err

    return {
        "title": title.strip(),
        creator_col: creator.strip(),
        "year": year,
        status_col: status,
        "rating": float(rating) if rating is not None else None,
        "cover_url": cover_url,
        "web_url": web_url,
    }, None


def build_media_blueprint(cfg):
    """Create a Flask Blueprint with full CRUD & Swagger docs for one media category."""
    table = cfg["table"]
    tag = cfg["tag"]
    singular = cfg["singular"]
    creator_col = cfg["creator_field"]
    status_col = cfg["status_field"]
    is_container = (table == "comics")

    bp = Blueprint(table, __name__)

    def list_items():
        db = get_db()
        clauses = []
        params = []

        title = request.args.get("title")
        creator = request.args.get(creator_col)
        year = request.args.get("year")
        raw_min = request.args.get("min_rating")

        if title:
            clauses.append("LOWER(title) LIKE ?")
            params.append(f"%{title.strip().lower()}%")

        if creator:
            clauses.append(f"LOWER({creator_col}) LIKE ?")
            params.append(f"%{creator.strip().lower()}%")

        if year is not None and year != "":
            try:
                year_int = int(year)
            except ValueError:
                return jsonify({"error": "Bad Request", "message": "year must be an integer."}), 400
            clauses.append("year = ?")
            params.append(year_int)

        min_rating_val = None
        if raw_min is not None and raw_min != "":
            try:
                min_rating_val = float(raw_min)
            except ValueError:
                return jsonify({"error": "Bad Request", "message": "min_rating must be a number."}), 400
            if not is_container:
                clauses.append("rating >= ?")
                params.append(min_rating_val)

        if request.args.get("ungrouped") == "true":
            clauses.append("collection_id IS NULL")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = db.execute(f"SELECT * FROM {table} {where} ORDER BY id ASC", params).fetchall()
        items = [_row_to_dict(r, creator_col, status_col, table=table, db=db) for r in rows]
        if is_container and min_rating_val is not None:
            items = [it for it in items if it["rating"] is not None and it["rating"] >= min_rating_val]
        return jsonify(items), 200

    list_items.__name__ = f"list_{table}"
    list_items.__doc__ = f"""
    Get all {tag.lower()}
    ---
    tags:
      - {tag}
    parameters:
      - name: title
        in: query
        type: string
        required: false
        description: Filter by title
      - name: {creator_col}
        in: query
        type: string
        required: false
        description: Filter by {creator_col}
      - name: year
        in: query
        type: integer
        required: false
        description: Filter by release year
      - name: min_rating
        in: query
        type: number
        required: false
        description: Filter by minimum rating
    responses:
      200:
        description: A list of {tag.lower()}
    """

    def create_item():
        data = request.get_json(silent=True) or {}
        clean, err = _validate_full(data, creator_col, status_col, is_container=is_container)
        if err:
            return jsonify({"error": "Bad Request", "message": err}), 400

        db = get_db()
        col_id, sub_id, ref_err = parse_collection_refs(db, table, data)
        if ref_err:
            return jsonify({"error": "Bad Request", "message": ref_err}), 400
        cur = db.execute(
            f"INSERT INTO {table} (title, {creator_col}, year, {status_col}, rating, cover_url, web_url, collection_id, subcollection_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean["title"],
                clean[creator_col],
                clean["year"],
                int(clean[status_col]),
                None if is_container else clean["rating"],
                clean["cover_url"],
                clean["web_url"],
                col_id,
                sub_id,
            ),
        )
        db.commit()
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (cur.lastrowid,)).fetchone()
        return jsonify(_row_to_dict(row, creator_col, status_col, table=table, db=db)), 201

    create_item.__name__ = f"create_{table}"
    create_item.__doc__ = f"""
    Create a new {singular}
    ---
    tags:
      - {tag}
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
            - {creator_col}
            - year
          properties:
            title:
              type: string
            {creator_col}:
              type: string
            year:
              type: integer
            {status_col}:
              type: boolean
            rating:
              type: number
    responses:
      201:
        description: Created {singular}
      400:
        description: Validation error
    """

    def get_item(item_id):
        db = get_db()
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            return jsonify({"error": "Not Found", "message": f"{tag} item not found"}), 404
        return jsonify(_row_to_dict(row, creator_col, status_col, table=table, db=db)), 200

    get_item.__name__ = f"get_{table}_item"
    get_item.__doc__ = f"""
    Get a {singular} by ID
    ---
    tags:
      - {tag}
    parameters:
      - in: path
        name: item_id
        type: integer
        required: true
    responses:
      200:
        description: A single {singular}
      404:
        description: Not found
    """

    def update_item(item_id):
        db = get_db()
        existing = db.execute(f"SELECT id FROM {table} WHERE id = ?", (item_id,)).fetchone()
        if existing is None:
            return jsonify({"error": "Not Found", "message": f"{tag} item not found"}), 404

        data = request.get_json(silent=True) or {}
        clean, err = _validate_full(data, creator_col, status_col, is_container=is_container)
        if err:
            return jsonify({"error": "Bad Request", "message": err}), 400

        if "collection_id" in data or "subcollection_id" in data:
            col_id, sub_id, ref_err = parse_collection_refs(db, table, data)
            if ref_err:
                return jsonify({"error": "Bad Request", "message": ref_err}), 400
            db.execute(
                f"UPDATE {table} SET title = ?, {creator_col} = ?, year = ?, {status_col} = ?, rating = ?, cover_url = ?, web_url = ?, collection_id = ?, subcollection_id = ? WHERE id = ?",
                (
                    clean["title"],
                    clean[creator_col],
                    clean["year"],
                    int(clean[status_col]),
                    None if is_container else clean["rating"],
                    clean["cover_url"],
                    clean["web_url"],
                    col_id,
                    sub_id,
                    item_id,
                ),
            )
        else:
            db.execute(
                f"UPDATE {table} SET title = ?, {creator_col} = ?, year = ?, {status_col} = ?, rating = ?, cover_url = ?, web_url = ? WHERE id = ?",
                (
                    clean["title"],
                    clean[creator_col],
                    clean["year"],
                    int(clean[status_col]),
                    None if is_container else clean["rating"],
                    clean["cover_url"],
                    clean["web_url"],
                    item_id,
                ),
            )
        db.commit()
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()
        return jsonify(_row_to_dict(row, creator_col, status_col, table=table, db=db)), 200

    update_item.__name__ = f"update_{table}_item"
    update_item.__doc__ = f"""
    Replace a {singular} by ID
    ---
    tags:
      - {tag}
    parameters:
      - in: path
        name: item_id
        type: integer
        required: true
      - in: body
        name: body
        required: true
        schema:
          type: object
          required:
            - title
            - {creator_col}
            - year
          properties:
            title:
              type: string
            {creator_col}:
              type: string
            year:
              type: integer
            {status_col}:
              type: boolean
            rating:
              type: number
    responses:
      200:
        description: Updated {singular}
      400:
        description: Validation error
      404:
        description: Not found
    """

    def patch_item(item_id):
        db = get_db()
        existing = db.execute(f"SELECT id FROM {table} WHERE id = ?", (item_id,)).fetchone()
        if existing is None:
            return jsonify({"error": "Not Found", "message": f"{tag} item not found"}), 404

        data = request.get_json(silent=True)
        if not data or not isinstance(data, dict):
            return jsonify({"error": "Bad Request", "message": "JSON body required."}), 400

        updates = []
        values = []

        if "title" in data:
            val = data["title"]
            if not isinstance(val, str) or not val.strip():
                return jsonify({"error": "Bad Request", "message": "Title must be a non-empty string."}), 400
            updates.append("title = ?")
            values.append(val.strip())

        if creator_col in data:
            val = data[creator_col]
            if not isinstance(val, str) or not val.strip():
                return jsonify({"error": "Bad Request", "message": f"{creator_col.capitalize()} must be a non-empty string."}), 400
            updates.append(f"{creator_col} = ?")
            values.append(val.strip())

        if "year" in data:
            val = data["year"]
            if val is None or not isinstance(val, int) or isinstance(val, bool):
                return jsonify({"error": "Bad Request", "message": "Year must be an integer."}), 400
            updates.append("year = ?")
            values.append(val)

        if status_col in data:
            val = data[status_col]
            if not isinstance(val, bool):
                return jsonify({"error": "Bad Request", "message": f"{status_col.capitalize()} must be a boolean."}), 400
            updates.append(f"{status_col} = ?")
            values.append(int(val))

        if not is_container and "rating" in data:
            val = data["rating"]
            if val is not None and (not isinstance(val, (int, float)) or isinstance(val, bool)):
                return jsonify({"error": "Bad Request", "message": "Rating must be a number."}), 400
            updates.append("rating = ?")
            values.append(float(val) if val is not None else None)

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
            cur_row = db.execute(f"SELECT collection_id, subcollection_id FROM {table} WHERE id = ?", (item_id,)).fetchone()
            merged = {
                "collection_id": data.get("collection_id", cur_row["collection_id"]),
                "subcollection_id": data.get("subcollection_id", cur_row["subcollection_id"] if "collection_id" not in data else None),
            }
            col_id, sub_id, ref_err = parse_collection_refs(db, table, merged)
            if ref_err:
                return jsonify({"error": "Bad Request", "message": ref_err}), 400
            updates.extend(["collection_id = ?", "subcollection_id = ?"])
            values.extend([col_id, sub_id])

        if not updates:
            return jsonify({"error": "Bad Request", "message": "No valid fields provided to update."}), 400

        values.append(item_id)
        db.execute(f"UPDATE {table} SET {', '.join(updates)} WHERE id = ?", values)
        db.commit()
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()
        return jsonify(_row_to_dict(row, creator_col, status_col, table=table, db=db)), 200

    patch_item.__name__ = f"patch_{table}_item"
    patch_item.__doc__ = f"""
    Partially update a {singular} by ID
    ---
    tags:
      - {tag}
    parameters:
      - in: path
        name: item_id
        type: integer
        required: true
      - in: body
        name: body
        required: true
        schema:
          type: object
          properties:
            title:
              type: string
            {creator_col}:
              type: string
            year:
              type: integer
            {status_col}:
              type: boolean
            rating:
              type: number
    responses:
      200:
        description: Updated {singular}
      400:
        description: Validation error
      404:
        description: Not found
    """

    def delete_item(item_id):
        db = get_db()
        if table == "comics":
            volume_rows = db.execute(
                "SELECT file_url, cover_url FROM comic_volumes WHERE series_id = ?",
                (item_id,),
            ).fetchall()
            for volume in volume_rows:
                delete_comic_volume_media(volume["file_url"], volume["cover_url"])
            series = db.execute(
                "SELECT cover_url FROM comics WHERE id = ?", (item_id,)
            ).fetchone()
            if series is None:
                return jsonify({"error": "Not Found", "message": f"{tag} item not found"}), 404
            delete_cover_url(series["cover_url"])
        else:
            existing = db.execute(
                f"SELECT cover_url FROM {table} WHERE id = ?", (item_id,)
            ).fetchone()
            if existing is None:
                return jsonify({"error": "Not Found", "message": f"{tag} item not found"}), 404
            delete_cover_url(existing["cover_url"])
        cur = db.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
        db.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "Not Found", "message": f"{tag} item not found"}), 404
        return make_response("", 204)

    delete_item.__name__ = f"delete_{table}_item"
    delete_item.__doc__ = f"""
    Delete a {singular} by ID
    ---
    tags:
      - {tag}
    parameters:
      - in: path
        name: item_id
        type: integer
        required: true
    responses:
      204:
        description: Deleted successfully
      404:
        description: Not found
    """

    bp.add_url_rule(f"/{table}", methods=["GET"], view_func=list_items)
    bp.add_url_rule(f"/{table}", methods=["POST"], view_func=create_item)
    bp.add_url_rule(f"/{table}/<int:item_id>", methods=["GET"], view_func=get_item)
    bp.add_url_rule(f"/{table}/<int:item_id>", methods=["PUT"], view_func=update_item)
    bp.add_url_rule(f"/{table}/<int:item_id>", methods=["PATCH"], view_func=patch_item)
    bp.add_url_rule(f"/{table}/<int:item_id>", methods=["DELETE"], view_func=delete_item)
    return bp


def register_media_blueprints(app):
    """Register all configured media category blueprints on the Flask app."""
    for cfg in MEDIA_CATEGORIES:
        app.register_blueprint(build_media_blueprint(cfg))
