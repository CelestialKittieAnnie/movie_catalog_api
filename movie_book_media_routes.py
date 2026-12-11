"""Movies video upload/progress and Books document upload/extraction/progress routes."""

import json
import mimetypes
import os
import shutil
import uuid
from flask import Blueprint, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

import db as db_mod
from db import BASE_DIR, get_book_dir, get_db, get_movie_video_dir
from media_storage import (
    ALLOWED_BOOK_EXTENSIONS,
    extract_document_pages,
    is_known_document_signature,
    process_uploaded_video,
    safe_upload_filename,
    save_auto_cover,
    serialize_book_row,
    serialize_movie_row,
)

movie_book_media_bp = Blueprint("movie_book_media", __name__)


# --- Movies Video Upload & Progress ---


@movie_book_media_bp.route("/api/movies/upload_video", methods=["POST"])
def upload_movie_video():
    """
    Upload a video of any format/length for a movie into videos/movies/ with browser-compatible audio
    ---
    tags:
      - Movies
    consumes:
      - multipart/form-data
    responses:
      201:
        description: Video uploaded and prepared for streaming
      400:
        description: Invalid file or upload error
    """
    uploaded = request.files.get("video") or request.files.get("file")
    folder_key = f"movie_{uuid.uuid4().hex[:12]}"
    video_dir = get_movie_video_dir(folder_key)
    result, err = process_uploaded_video(uploaded, video_dir, db_mod.VIDEOS_DIR)
    if err:
        shutil.rmtree(video_dir, ignore_errors=True)
        return jsonify({"error": "Bad Request", "message": err}), 400
    return jsonify(result), 201


@movie_book_media_bp.route("/api/movies/<int:movie_id>/progress", methods=["PATCH", "POST"])
def update_movie_progress(movie_id):
    """
    Update movie playback position and automatic watching-star state
    ---
    tags:
      - Movies
    responses:
      200:
        description: Movie playback progress updated
      404:
        description: Movie not found
    """
    db = get_db()
    row = db.execute(
        """
        SELECT m.*, d.name AS director
        FROM movies AS m
        LEFT JOIN directors AS d ON m.director_id = d.id
        WHERE m.id = ?
        """,
        (movie_id,),
    ).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Movie not found"}), 404

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON body required."}), 400

    pos = data.get("position_seconds")
    dur = data.get("duration_seconds")
    finished = data.get("finished")

    if pos is not None:
        if not isinstance(pos, (int, float)) or isinstance(pos, bool) or pos < 0:
            return jsonify({"error": "Bad Request", "message": "position_seconds must be a non-negative number."}), 400
        pos_val = round(float(pos), 2)
    else:
        pos_val = round(float(row["last_position_seconds"] or 0), 2)

    eff_dur = row["duration_seconds"]
    if dur is not None:
        if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur < 0:
            return jsonify({"error": "Bad Request", "message": "duration_seconds must be a non-negative number."}), 400
        eff_dur = round(float(dur), 2) if dur > 0 else row["duration_seconds"]

    is_finished = finished is True
    if not is_finished and finished is not False and eff_dur and eff_dur >= 5 and pos_val >= eff_dur - 0.5:
        is_finished = True

    if is_finished:
        new_watched = 1
        new_in_progress = 0
        new_pos = 0.0
    else:
        new_watched = int(bool(row["watched"]))
        start_threshold = 0.25 if (eff_dur is not None and 0 < eff_dur < 3.0) else 1.0
        if pos_val >= start_threshold:
            new_in_progress = 1
            new_pos = pos_val
        elif row["in_progress"]:
            new_in_progress = 1
            new_pos = pos_val
        else:
            new_in_progress = 0
            new_pos = 0.0

    db.execute(
        """
        UPDATE movies
        SET last_position_seconds = ?,
            duration_seconds = COALESCE(?, duration_seconds),
            in_progress = ?,
            watched = ?
        WHERE id = ?
        """,
        (new_pos, eff_dur, new_in_progress, new_watched, movie_id),
    )
    db.commit()

    updated = db.execute(
        """
        SELECT m.*, d.name AS director
        FROM movies AS m
        LEFT JOIN directors AS d ON m.director_id = d.id
        WHERE m.id = ?
        """,
        (movie_id,),
    ).fetchone()
    return jsonify(serialize_movie_row(updated)), 200


# --- Books File Upload, Serving, Pages & Progress ---


@movie_book_media_bp.route("/api/books/upload_book", methods=["POST"])
def upload_book_file():
    """
    Upload any book file (EPUB, PDF, CBZ, CBR, TXT, MD, RTF, DOC, DOCX, ODT, HTML, FB2) and extract pages
    ---
    tags:
      - Books
    consumes:
      - multipart/form-data
    responses:
      201:
        description: Book file stored and pages prepared
      400:
        description: Invalid file or unsupported format
    """
    uploaded = request.files.get("book") or request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "Bad Request", "message": "No book file provided."}), 400

    safe_name = safe_upload_filename(uploaded.filename, fallback_stem="book")
    if not safe_name:
        return jsonify({"error": "Bad Request", "message": "Invalid filename."}), 400

    _, ext = os.path.splitext(safe_name)
    ext_lower = ext.lower()

    folder_key = f"book_{uuid.uuid4().hex[:12]}"
    book_dir = get_book_dir(folder_key)
    pages_dir = os.path.join(book_dir, "pages")
    os.makedirs(pages_dir, exist_ok=True)

    raw_path = os.path.join(book_dir, safe_name)
    uploaded.save(raw_path)

    if ext_lower not in ALLOWED_BOOK_EXTENSIONS and not is_known_document_signature(raw_path):
        shutil.rmtree(book_dir, ignore_errors=True)
        supported = ", ".join(sorted(e.lstrip(".").upper() for e in ALLOWED_BOOK_EXTENSIONS))
        return jsonify({"error": "Bad Request", "message": f"Unsupported book format. Supported: {supported}."}), 400

    url_prefix = f"/books_files/{folder_key}/pages"
    try:
        pages, first_page_path = extract_document_pages(
            raw_path, ext_lower, pages_dir, url_prefix, prefer_text=True
        )
    except Exception as exc:
        shutil.rmtree(book_dir, ignore_errors=True)
        return jsonify({"error": "Bad Request", "message": str(exc)}), 400

    if not pages:
        shutil.rmtree(book_dir, ignore_errors=True)
        return jsonify({"error": "Bad Request", "message": "No readable pages were found in that book file."}), 400

    auto_cover_url = save_auto_cover(first_page_path, "books", folder_key)
    rel_file = os.path.relpath(raw_path, db_mod.BOOKS_FILES_DIR).replace(os.sep, "/")
    rel_orig = os.path.relpath(raw_path, BASE_DIR).replace(os.sep, "/")

    return jsonify({
        "file_url": f"/books_files/{rel_file}",
        "original_file_path": rel_orig,
        "format": ext_lower.lstrip(".").upper() or "BOOK",
        "total_pages": len(pages),
        "pages": pages,
        "auto_cover_url": auto_cover_url,
    }), 201


@movie_book_media_bp.route("/books_files/<path:subpath>", methods=["GET"])
def serve_book_asset(subpath):
    """Safely serve stored book files and extracted reader page images."""
    root = os.path.realpath(db_mod.BOOKS_FILES_DIR)
    candidate = os.path.realpath(os.path.join(root, subpath))
    if candidate != root and not candidate.startswith(root + os.sep):
        return jsonify({"error": "Not Found", "message": "Book asset not found"}), 404
    if not os.path.isfile(candidate):
        return jsonify({"error": "Not Found", "message": "Book asset not found"}), 404
    directory = os.path.dirname(candidate)
    filename = os.path.basename(candidate)
    mime = mimetypes.guess_type(candidate)[0] or "application/octet-stream"
    return send_from_directory(directory, filename, mimetype=mime)


@movie_book_media_bp.route("/api/books/<int:book_id>/pages", methods=["GET"])
def get_book_pages(book_id):
    """Return extracted reader page manifest and resume position for a book."""
    db = get_db()
    row = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Book not found"}), 404

    try:
        pages = json.loads(row["pages_manifest_json"]) if row["pages_manifest_json"] else []
    except (TypeError, ValueError):
        pages = []

    return jsonify({
        "book": serialize_book_row(row),
        "pages": pages,
    }), 200


@movie_book_media_bp.route("/api/books/<int:book_id>/progress", methods=["PATCH", "POST"])
def update_book_progress(book_id):
    """
    Update book reading page and automatic reading-star state
    ---
    tags:
      - Books
    responses:
      200:
        description: Book reading progress updated
      404:
        description: Book not found
    """
    db = get_db()
    row = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Book not found"}), 404

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON body required."}), 400

    last_page = data.get("last_page")
    finished = data.get("finished")
    opened = data.get("opened")
    if "opened" in data and not isinstance(opened, bool):
        return jsonify({"error": "Bad Request", "message": "opened must be a boolean."}), 400

    total_pages = int(row["total_pages"] or 0)
    if last_page is not None:
        if not isinstance(last_page, int) or isinstance(last_page, bool) or last_page < 1:
            return jsonify({"error": "Bad Request", "message": "last_page must be a positive integer."}), 400
        clamped_page = min(last_page, total_pages) if total_pages > 0 else last_page
    else:
        clamped_page = int(row["last_page"] or 1)
        if total_pages > 0:
            clamped_page = max(1, min(clamped_page, total_pages))

    is_finished = finished is True
    if not is_finished and finished is not False and total_pages >= 2 and clamped_page >= total_pages:
        is_finished = True

    if is_finished:
        new_read = 1
        new_in_progress = 0
        new_page = 1
    else:
        new_read = int(bool(row["read"]))
        if row["read"]:
            new_in_progress = 0
            new_page = 1
        elif opened is True:
            new_in_progress = 1
            new_page = clamped_page
        elif clamped_page >= 2:
            new_in_progress = 1
            new_page = clamped_page
        elif row["in_progress"]:
            new_in_progress = 1
            new_page = 1
        else:
            new_in_progress = 0
            new_page = 1

    db.execute(
        "UPDATE books SET last_page = ?, in_progress = ?, read = ? WHERE id = ?",
        (new_page, new_in_progress, new_read, book_id),
    )
    db.commit()

    updated = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    return jsonify(serialize_book_row(updated)), 200
