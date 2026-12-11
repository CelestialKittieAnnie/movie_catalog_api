"""Comic Series, Volumes, CBZ/CBR/PDF/EPUB extraction, page streaming, and reader progress routes."""

import json
import mimetypes
import os
import shutil
import uuid
from flask import Blueprint, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

import db as db_mod
from db import (
    BASE_DIR,
    compute_comic_series_rating,
    get_comic_volume_dir,
    get_db,
    validate_cover_url,
    validate_web_url,
)
from media_storage import (
    ALLOWED_COMIC_EXTENSIONS,
    delete_comic_volume_media,
    extract_document_pages,
    is_known_document_signature,
    safe_upload_filename,
    save_auto_cover,
    validate_media_url,
)

comic_volumes_bp = Blueprint("comic_volumes", __name__)


def _series_to_dict(db, row):
    series_id = row["id"]
    vol_count = db.execute(
        "SELECT COUNT(*) FROM comic_volumes WHERE series_id = ?", (series_id,)
    ).fetchone()[0]
    total_pages = db.execute(
        "SELECT COALESCE(SUM(total_pages), 0) FROM comic_volumes WHERE series_id = ?", (series_id,)
    ).fetchone()[0]
    cur_vol_id = row["current_volume_id"]
    cur_vol = None
    if cur_vol_id is not None:
        vrow = db.execute(
            "SELECT * FROM comic_volumes WHERE id = ? AND series_id = ?",
            (cur_vol_id, series_id),
        ).fetchone()
        if vrow:
            cur_vol = _volume_to_dict(vrow, current_volume_id=cur_vol_id, include_manifest=False)
    return {
        "id": series_id,
        "title": row["title"],
        "author": row["author"],
        "year": row["year"],
        "read": bool(row["read"]),
        "rating": compute_comic_series_rating(db, series_id),
        "cover_url": row["cover_url"],
        "web_url": row["web_url"],
        "collection_id": row["collection_id"],
        "subcollection_id": row["subcollection_id"],
        "current_volume_id": cur_vol["id"] if cur_vol else None,
        "current_volume": cur_vol,
        "volume_count": vol_count,
        "total_pages": int(total_pages or 0),
    }


def _volume_to_dict(row, current_volume_id=None, include_manifest=False):
    result = {
        "id": row["id"],
        "series_id": row["series_id"],
        "volume_number": row["volume_number"],
        "title": row["title"] or f"Volume {row['volume_number']}",
        "rating": row["rating"],
        "read": bool(row["read"]),
        "cover_url": row["cover_url"],
        "web_url": row["web_url"],
        "file_url": row["file_url"],
        "original_file_path": row["original_file_path"],
        "format": row["format"],
        "total_pages": int(row["total_pages"] or 0),
        "last_page": int(row["last_page"] or 1),
        "is_currently_reading": (current_volume_id is not None and row["id"] == current_volume_id),
    }
    if include_manifest:
        raw_manifest = row["pages_manifest_json"]
        try:
            result["pages"] = json.loads(raw_manifest) if raw_manifest else []
        except (TypeError, ValueError):
            result["pages"] = []
    return result


# --- Page Route ---


@comic_volumes_bp.route("/comics_series/<int:series_id>", methods=["GET"])
def comic_series_page(series_id):
    row = get_db().execute("SELECT id FROM comics WHERE id = ?", (series_id,)).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Comic series not found"}), 404
    return send_from_directory(BASE_DIR, "comic_series.html")


# --- Series & Volumes API ---


@comic_volumes_bp.route("/api/comics/<int:series_id>/detail", methods=["GET"])
def get_comic_series_detail(series_id):
    """
    Get a comic series with all its volumes and computed average rating
    ---
    tags:
      - Comics
    responses:
      200:
        description: Comic series detail with volumes
      404:
        description: Comic series not found
    """
    db = get_db()
    series_row = db.execute("SELECT * FROM comics WHERE id = ?", (series_id,)).fetchone()
    if series_row is None:
        return jsonify({"error": "Not Found", "message": "Comic series not found"}), 404

    series_dict = _series_to_dict(db, series_row)
    cur_vol_id = series_dict["current_volume_id"]
    vol_rows = db.execute(
        "SELECT * FROM comic_volumes WHERE series_id = ? ORDER BY volume_number ASC, id ASC",
        (series_id,),
    ).fetchall()
    return jsonify({
        "series": series_dict,
        "volumes": [_volume_to_dict(vr, current_volume_id=cur_vol_id, include_manifest=False) for vr in vol_rows],
        "current_volume": series_dict["current_volume"],
    }), 200


@comic_volumes_bp.route("/api/comics/<int:series_id>/upload", methods=["POST"])
def upload_comic_file(series_id):
    """
    Upload a CBZ, CBR, PDF, or EPUB comic volume into structured storage and extract reader pages
    ---
    tags:
      - Comic Volumes
    consumes:
      - multipart/form-data
    responses:
      201:
        description: Comic file stored and pages prepared
      400:
        description: Invalid file or unsupported format
      404:
        description: Comic series not found
    """
    db = get_db()
    series_row = db.execute("SELECT id FROM comics WHERE id = ?", (series_id,)).fetchone()
    if series_row is None:
        return jsonify({"error": "Not Found", "message": "Comic series not found"}), 404

    uploaded = request.files.get("comic") or request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "Bad Request", "message": "No comic file provided."}), 400

    safe_name = safe_upload_filename(uploaded.filename, fallback_stem="comic")
    if not safe_name:
        return jsonify({"error": "Bad Request", "message": "Invalid filename."}), 400

    _, ext = os.path.splitext(safe_name)
    ext_lower = ext.lower()

    folder_key = f"vol_{uuid.uuid4().hex[:12]}"
    vol_dir = get_comic_volume_dir(series_id, folder_key)
    pages_dir = os.path.join(vol_dir, "pages")
    os.makedirs(pages_dir, exist_ok=True)

    raw_path = os.path.join(vol_dir, safe_name)
    uploaded.save(raw_path)

    if ext_lower not in ALLOWED_COMIC_EXTENSIONS and not is_known_document_signature(raw_path):
        shutil.rmtree(vol_dir, ignore_errors=True)
        return jsonify({
            "error": "Bad Request",
            "message": "Unsupported comic file. Upload a CBZ, CBR, CNR, CB7, CBT, PDF, or EPUB archive.",
        }), 400

    url_prefix = f"/comics_files/series_{int(series_id)}/{folder_key}/pages"
    try:
        pages, first_page_path = extract_document_pages(
            raw_path, ext_lower, pages_dir, url_prefix, prefer_text=False
        )
    except Exception as exc:
        shutil.rmtree(vol_dir, ignore_errors=True)
        return jsonify({"error": "Bad Request", "message": str(exc)}), 400

    if not pages:
        shutil.rmtree(vol_dir, ignore_errors=True)
        return jsonify({"error": "Bad Request", "message": "No readable comic pages were found in that file."}), 400

    auto_cover_url = save_auto_cover(first_page_path, "comic_volumes", folder_key)
    rel_file = os.path.relpath(raw_path, db_mod.COMICS_FILES_DIR).replace(os.sep, "/")
    rel_orig = os.path.relpath(raw_path, BASE_DIR).replace(os.sep, "/")

    return jsonify({
        "file_url": f"/comics_files/{rel_file}",
        "original_file_path": rel_orig,
        "format": ext_lower.lstrip(".").upper() or "COMIC",
        "total_pages": len(pages),
        "pages": pages,
        "auto_cover_url": auto_cover_url,
    }), 201


@comic_volumes_bp.route("/comics_files/<path:subpath>", methods=["GET"])
def serve_comic_asset(subpath):
    """Safely serve stored comic files and extracted reader page images."""
    root = os.path.realpath(db_mod.COMICS_FILES_DIR)
    candidate = os.path.realpath(os.path.join(root, subpath))
    if candidate != root and not candidate.startswith(root + os.sep):
        return jsonify({"error": "Not Found", "message": "Comic asset not found"}), 404
    if not os.path.isfile(candidate):
        return jsonify({"error": "Not Found", "message": "Comic asset not found"}), 404
    directory = os.path.dirname(candidate)
    filename = os.path.basename(candidate)
    mime = mimetypes.guess_type(candidate)[0] or "application/octet-stream"
    return send_from_directory(directory, filename, mimetype=mime)


def _validate_comic_file_url(val):
    return validate_media_url(val, "/comics_files/", "file_url")


def _validate_volume_payload(data):
    if not isinstance(data, dict):
        return None, "Request body must be a JSON object."

    vol_num = data.get("volume_number")
    raw_title = data.get("title")
    rating = data.get("rating")
    read_val = data.get("read", False)
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))
    file_url, file_err = _validate_comic_file_url(data.get("file_url"))
    original_file_path = data.get("original_file_path")
    fmt = data.get("format")
    total_pages = data.get("total_pages", 0)
    pages = data.get("pages")

    if not isinstance(vol_num, int) or isinstance(vol_num, bool) or vol_num < 1:
        return None, "volume_number is required and must be a positive integer."
    if raw_title is None or (isinstance(raw_title, str) and not raw_title.strip()):
        title = f"Volume {vol_num}"
    elif isinstance(raw_title, str):
        title = raw_title.strip()
    else:
        return None, "title must be a string."
    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return None, "rating must be a number if provided."
    if not isinstance(read_val, bool):
        return None, "read must be a boolean."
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

    return {
        "volume_number": vol_num,
        "title": title,
        "rating": float(rating) if rating is not None else None,
        "read": read_val,
        "cover_url": cover_url,
        "web_url": web_url,
        "file_url": file_url,
        "original_file_path": original_file_path.strip() if original_file_path else None,
        "format": fmt.strip().upper() if fmt else None,
        "total_pages": len(pages) if pages is not None else total_pages,
        "pages_manifest_json": json.dumps(pages) if pages is not None else None,
    }, None


@comic_volumes_bp.route("/api/comics/<int:series_id>/volumes", methods=["POST"])
def create_comic_volume(series_id):
    """
    Create a comic volume inside a comic series
    ---
    tags:
      - Comic Volumes
    responses:
      201:
        description: Volume created
      400:
        description: Validation error
      404:
        description: Comic series not found
    """
    db = get_db()
    series_row = db.execute("SELECT id, current_volume_id FROM comics WHERE id = ?", (series_id,)).fetchone()
    if series_row is None:
        return jsonify({"error": "Not Found", "message": "Comic series not found"}), 404

    data = request.get_json(silent=True) or {}
    clean, err = _validate_volume_payload(data)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400

    cur = db.execute(
        """
        INSERT INTO comic_volumes (
            series_id, volume_number, title, rating, read, cover_url, web_url,
            file_url, original_file_path, format, total_pages, last_page, pages_manifest_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            series_id,
            clean["volume_number"],
            clean["title"],
            clean["rating"],
            int(clean["read"]),
            clean["cover_url"],
            clean["web_url"],
            clean["file_url"],
            clean["original_file_path"],
            clean["format"],
            clean["total_pages"],
            clean["pages_manifest_json"],
        ),
    )
    db.commit()
    vol_row = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(_volume_to_dict(vol_row, current_volume_id=series_row["current_volume_id"], include_manifest=False)), 201


@comic_volumes_bp.route("/api/comic_volumes/<int:vol_id>", methods=["GET"])
def get_comic_volume(vol_id):
    db = get_db()
    vol_row = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (vol_id,)).fetchone()
    if vol_row is None:
        return jsonify({"error": "Not Found", "message": "Comic volume not found"}), 404
    series_row = db.execute("SELECT current_volume_id FROM comics WHERE id = ?", (vol_row["series_id"],)).fetchone()
    return jsonify(_volume_to_dict(
        vol_row,
        current_volume_id=series_row["current_volume_id"] if series_row else None,
        include_manifest=False,
    )), 200


@comic_volumes_bp.route("/api/comic_volumes/<int:vol_id>/pages", methods=["GET"])
def get_comic_volume_pages(vol_id):
    """Return page manifest and current resume page for the built-in comic reader."""
    db = get_db()
    vol_row = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (vol_id,)).fetchone()
    if vol_row is None:
        return jsonify({"error": "Not Found", "message": "Comic volume not found"}), 404
    series_row = db.execute("SELECT current_volume_id FROM comics WHERE id = ?", (vol_row["series_id"],)).fetchone()
    return jsonify(_volume_to_dict(
        vol_row,
        current_volume_id=series_row["current_volume_id"] if series_row else None,
        include_manifest=True,
    )), 200


@comic_volumes_bp.route("/api/comic_volumes/<int:vol_id>", methods=["PUT"])
def update_comic_volume(vol_id):
    db = get_db()
    existing = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (vol_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Comic volume not found"}), 404

    data = request.get_json(silent=True) or {}
    clean, err = _validate_volume_payload(data)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400

    # Keep existing pages manifest & total_pages if file wasn't changed or cleared
    if clean["file_url"] == existing["file_url"]:
        pages_json = clean["pages_manifest_json"] if clean["pages_manifest_json"] is not None else existing["pages_manifest_json"]
        total_pages = clean["total_pages"] or existing["total_pages"]
        next_last_page = 1 if clean["read"] else int(existing["last_page"] or 1)
    else:
        pages_json = clean["pages_manifest_json"]
        total_pages = clean["total_pages"]
        next_last_page = 1

    db.execute(
        """
        UPDATE comic_volumes
        SET volume_number = ?, title = ?, rating = ?, read = ?, cover_url = ?, web_url = ?,
            file_url = ?, original_file_path = ?, format = ?, total_pages = ?,
            last_page = ?, pages_manifest_json = ?
        WHERE id = ?
        """,
        (
            clean["volume_number"],
            clean["title"],
            clean["rating"],
            int(clean["read"]),
            clean["cover_url"],
            clean["web_url"],
            clean["file_url"],
            clean["original_file_path"],
            clean["format"],
            total_pages,
            next_last_page,
            pages_json,
            vol_id,
        ),
    )
    if clean["read"] or clean["file_url"] != existing["file_url"]:
        db.execute(
            "UPDATE comics SET current_volume_id = NULL WHERE id = ? AND current_volume_id = ?",
            (existing["series_id"], vol_id),
        )
    db.commit()

    series_row = db.execute("SELECT current_volume_id FROM comics WHERE id = ?", (existing["series_id"],)).fetchone()
    updated = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (vol_id,)).fetchone()
    return jsonify(_volume_to_dict(
        updated,
        current_volume_id=series_row["current_volume_id"] if series_row else None,
        include_manifest=False,
    )), 200


@comic_volumes_bp.route("/api/comic_volumes/<int:vol_id>/progress", methods=["PATCH", "POST"])
def update_comic_volume_progress(vol_id):
    """
    Save comic volume reading page and only set/clear the series gold star when started/finished
    ---
    tags:
      - Comic Volumes
    responses:
      200:
        description: Reading progress saved
      400:
        description: Validation error
      404:
        description: Comic volume not found
    """
    db = get_db()
    existing = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (vol_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Comic volume not found"}), 404

    data = request.get_json(silent=True, force=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON object required."}), 400

    max_p = int(existing["total_pages"] or 0)
    opened = data.get("opened")
    if "opened" in data and not isinstance(opened, bool):
        return jsonify({"error": "Bad Request", "message": "opened must be a boolean."}), 400
    lp = data.get("last_page")
    if lp is not None:
        if not isinstance(lp, int) or isinstance(lp, bool) or lp < 1:
            return jsonify({"error": "Bad Request", "message": "last_page must be an integer >= 1."}), 400
        clamped = min(lp, max_p) if max_p > 0 else lp
    else:
        clamped = int(existing["last_page"] or 1)
        if max_p > 0:
            clamped = max(1, min(clamped, max_p))

    finished = data.get("finished")
    if "read" in data:
        if not isinstance(data["read"], bool):
            return jsonify({"error": "Bad Request", "message": "read must be a boolean."}), 400
        if data["read"]:
            finished = True

    is_finished = finished is True
    if not is_finished and finished is not False and max_p >= 2 and clamped >= max_p:
        is_finished = True

    series_row = db.execute("SELECT current_volume_id FROM comics WHERE id = ?", (existing["series_id"],)).fetchone()
    currently_active = series_row is not None and series_row["current_volume_id"] == vol_id

    if is_finished:
        db.execute("UPDATE comic_volumes SET read = 1, last_page = 1 WHERE id = ?", (vol_id,))
        if currently_active:
            db.execute("UPDATE comics SET current_volume_id = NULL WHERE id = ?", (existing["series_id"],))
    else:
        if existing["read"]:
            db.execute("UPDATE comic_volumes SET last_page = 1 WHERE id = ?", (vol_id,))
        elif opened is True:
            db.execute("UPDATE comic_volumes SET last_page = ? WHERE id = ?", (clamped, vol_id))
            db.execute("UPDATE comics SET current_volume_id = ? WHERE id = ?", (vol_id, existing["series_id"]))
        elif clamped >= 2:
            db.execute("UPDATE comic_volumes SET last_page = ? WHERE id = ?", (clamped, vol_id))
            db.execute("UPDATE comics SET current_volume_id = ? WHERE id = ?", (vol_id, existing["series_id"]))
        elif currently_active:
            db.execute("UPDATE comic_volumes SET last_page = 1 WHERE id = ?", (vol_id,))
        else:
            db.execute("UPDATE comic_volumes SET last_page = 1 WHERE id = ?", (vol_id,))

    db.commit()
    series_row = db.execute("SELECT current_volume_id FROM comics WHERE id = ?", (existing["series_id"],)).fetchone()
    updated = db.execute("SELECT * FROM comic_volumes WHERE id = ?", (vol_id,)).fetchone()
    return jsonify(_volume_to_dict(
        updated,
        current_volume_id=series_row["current_volume_id"] if series_row else None,
        include_manifest=False,
    )), 200


@comic_volumes_bp.route("/api/comic_volumes/<int:vol_id>", methods=["DELETE"])
def delete_comic_volume(vol_id):
    db = get_db()
    existing = db.execute(
        "SELECT series_id, file_url, cover_url FROM comic_volumes WHERE id = ?",
        (vol_id,),
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Comic volume not found"}), 404

    delete_comic_volume_media(existing["file_url"], existing["cover_url"])
    db.execute(
        "UPDATE comics SET current_volume_id = NULL WHERE id = ? AND current_volume_id = ?",
        (existing["series_id"], vol_id),
    )
    db.execute("DELETE FROM comic_volumes WHERE id = ?", (vol_id,))
    db.commit()
    return make_response("", 204)
