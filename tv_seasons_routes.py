"""TV Seasons, Episodes, progress tracking, and video upload/streaming routes."""

import os
from flask import Blueprint, jsonify, make_response, request, send_from_directory

import db as db_mod
from db import (
    BASE_DIR,
    compute_season_rating,
    compute_tv_show_rating,
    get_db,
    get_episode_video_dir,
    validate_cover_url,
    validate_web_url,
)
from media_storage import (
    delete_cover_url,
    delete_tv_episode_media,
    delete_tv_season_media,
    process_uploaded_video,
    serve_range_file,
    validate_media_url,
)

tv_seasons_bp = Blueprint("tv_seasons", __name__)


def _validate_video_url(val):
    return validate_media_url(val, "/videos/", "video_url")


def _show_to_dict(db, row):
    show_id = row["id"]
    season_count = db.execute(
        "SELECT COUNT(*) FROM tv_seasons WHERE show_id = ?", (show_id,)
    ).fetchone()[0]
    episode_count = db.execute(
        "SELECT COUNT(*) FROM tv_episodes WHERE show_id = ?", (show_id,)
    ).fetchone()[0]
    cur_ep_id = row["current_episode_id"]
    current_ep = None
    if cur_ep_id is not None:
        ep_row = db.execute(
            """
            SELECT e.*, s.season_number, s.title AS season_title
            FROM tv_episodes AS e
            JOIN tv_seasons AS s ON e.season_id = s.id
            WHERE e.id = ? AND e.show_id = ?
            """,
            (cur_ep_id, show_id),
        ).fetchone()
        if ep_row:
            current_ep = _episode_to_dict(ep_row, current_episode_id=cur_ep_id)
            current_ep["season_number"] = ep_row["season_number"]
            current_ep["season_title"] = ep_row["season_title"] or f"Season {ep_row['season_number']}"
    return {
        "id": show_id,
        "title": row["title"],
        "genre": row["genre"],
        "year": row["year"],
        "watched": bool(row["watched"]),
        "rating": compute_tv_show_rating(db, show_id),
        "cover_url": row["cover_url"],
        "collection_id": row["collection_id"],
        "subcollection_id": row["subcollection_id"],
        "current_episode_id": current_ep["id"] if current_ep else None,
        "current_episode": current_ep,
        "season_count": season_count,
        "episode_count": episode_count,
    }


def _season_to_dict(db, row, current_episode_id=None):
    season_id = row["id"]
    ep_rows = db.execute(
        "SELECT id FROM tv_episodes WHERE season_id = ? ORDER BY episode_number ASC, id ASC",
        (season_id,),
    ).fetchall()
    has_current = current_episode_id is not None and any(r["id"] == current_episode_id for r in ep_rows)
    return {
        "id": season_id,
        "show_id": row["show_id"],
        "season_number": row["season_number"],
        "title": row["title"] or f"Season {row['season_number']}",
        "overview": row["overview"] or "",
        "cover_url": row["cover_url"],
        "rating": compute_season_rating(db, season_id),
        "episode_count": len(ep_rows),
        "has_current_episode": has_current,
    }


def _episode_to_dict(row, current_episode_id=None):
    return {
        "id": row["id"],
        "show_id": row["show_id"],
        "season_id": row["season_id"],
        "episode_number": row["episode_number"],
        "title": row["title"],
        "rating": row["rating"],
        "watched": bool(row["watched"]),
        "preview_url": row["preview_url"],
        "web_url": row["web_url"],
        "video_url": row["video_url"],
        "original_video_path": row["original_video_path"],
        "duration_seconds": row["duration_seconds"],
        "last_position_seconds": float(row["last_position_seconds"] or 0.0),
        "is_currently_watching": (current_episode_id is not None and row["id"] == current_episode_id),
    }


# --- Page Routes ---


@tv_seasons_bp.route("/shows/<int:show_id>", methods=["GET"])
def show_page(show_id):
    row = get_db().execute("SELECT id FROM tv_shows WHERE id = ?", (show_id,)).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404
    return send_from_directory(BASE_DIR, "tv_show.html")


@tv_seasons_bp.route("/shows/<int:show_id>/seasons/<int:season_id>", methods=["GET"])
def season_page(show_id, season_id):
    row = get_db().execute(
        "SELECT id FROM tv_seasons WHERE id = ? AND show_id = ?",
        (season_id, show_id),
    ).fetchone()
    if row is None:
        return jsonify({"error": "Not Found", "message": "Season not found"}), 404
    return send_from_directory(BASE_DIR, "tv_show.html")


# --- TV Show & Season APIs ---


@tv_seasons_bp.route("/api/tv_shows/<int:show_id>/detail", methods=["GET"])
def get_show_detail(show_id):
    """
    Get a TV show with all of its seasons and computed average rating
    ---
    tags:
      - TV Seasons
    parameters:
      - name: show_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: TV show detail with seasons
      404:
        description: TV show not found
    """
    db = get_db()
    show_row = db.execute("SELECT * FROM tv_shows WHERE id = ?", (show_id,)).fetchone()
    if show_row is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404

    show_dict = _show_to_dict(db, show_row)
    cur_ep_id = show_dict["current_episode_id"]
    season_rows = db.execute(
        "SELECT * FROM tv_seasons WHERE show_id = ? ORDER BY season_number ASC, id ASC",
        (show_id,),
    ).fetchall()
    seasons = [_season_to_dict(db, sr, current_episode_id=cur_ep_id) for sr in season_rows]
    return jsonify({
        "show": show_dict,
        "seasons": seasons,
        "current_episode": show_dict["current_episode"],
    }), 200


@tv_seasons_bp.route("/api/tv_shows/<int:show_id>/seasons", methods=["POST"])
def create_season(show_id):
    """
    Create a season inside a TV show
    ---
    tags:
      - TV Seasons
    responses:
      201:
        description: Season created
      400:
        description: Validation error
      404:
        description: TV show not found
    """
    db = get_db()
    show_row = db.execute("SELECT id, current_episode_id FROM tv_shows WHERE id = ?", (show_id,)).fetchone()
    if show_row is None:
        return jsonify({"error": "Not Found", "message": "TV show not found"}), 404

    data = request.get_json(silent=True) or {}
    season_number = data.get("season_number")
    overview = data.get("overview", "")
    cover_url, cover_err = validate_cover_url(data.get("cover_url"))

    if not isinstance(season_number, int) or isinstance(season_number, bool) or season_number < 1:
        return jsonify({"error": "Bad Request", "message": "season_number is required and must be a positive integer."}), 400

    raw_title = data.get("title")
    if raw_title is None or (isinstance(raw_title, str) and not raw_title.strip()):
        title = f"Season {season_number}"
    elif isinstance(raw_title, str):
        title = raw_title.strip()
    else:
        return jsonify({"error": "Bad Request", "message": "title must be a string."}), 400

    if not isinstance(overview, str):
        return jsonify({"error": "Bad Request", "message": "overview must be a string."}), 400
    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400

    cur = db.execute(
        "INSERT INTO tv_seasons (show_id, season_number, title, overview, cover_url) VALUES (?, ?, ?, ?, ?)",
        (show_id, season_number, title, overview.strip(), cover_url),
    )
    db.commit()
    row = db.execute("SELECT * FROM tv_seasons WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(_season_to_dict(db, row, current_episode_id=show_row["current_episode_id"])), 201


@tv_seasons_bp.route("/api/tv_seasons/<int:season_id>", methods=["GET"])
def get_season_detail(season_id):
    """
    Get a TV season with its parent show and ordered episodes
    ---
    tags:
      - TV Seasons
    responses:
      200:
        description: Season detail with episodes
      404:
        description: Season not found
    """
    db = get_db()
    season_row = db.execute("SELECT * FROM tv_seasons WHERE id = ?", (season_id,)).fetchone()
    if season_row is None:
        return jsonify({"error": "Not Found", "message": "Season not found"}), 404

    show_row = db.execute("SELECT * FROM tv_shows WHERE id = ?", (season_row["show_id"],)).fetchone()
    show_dict = _show_to_dict(db, show_row)
    cur_ep_id = show_dict["current_episode_id"]

    ep_rows = db.execute(
        "SELECT * FROM tv_episodes WHERE season_id = ? ORDER BY episode_number ASC, id ASC",
        (season_id,),
    ).fetchall()
    return jsonify({
        "show": show_dict,
        "season": _season_to_dict(db, season_row, current_episode_id=cur_ep_id),
        "episodes": [_episode_to_dict(ep, current_episode_id=cur_ep_id) for ep in ep_rows],
    }), 200


@tv_seasons_bp.route("/api/tv_seasons/<int:season_id>", methods=["PUT"])
def update_season(season_id):
    """
    Update a TV season's metadata
    ---
    tags:
      - TV Seasons
    responses:
      200:
        description: Season updated
      400:
        description: Validation error
      404:
        description: Season not found
    """
    db = get_db()
    existing = db.execute("SELECT * FROM tv_seasons WHERE id = ?", (season_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Season not found"}), 404

    for row in db.execute(
        "SELECT preview_url FROM tv_episodes WHERE season_id = ?", (season_id,)
    ).fetchall():
        delete_cover_url(row["preview_url"])

    data = request.get_json(silent=True) or {}
    season_number = data.get("season_number", existing["season_number"])
    overview = data.get("overview", existing["overview"])
    cover_url, cover_err = validate_cover_url(
        data["cover_url"] if "cover_url" in data else existing["cover_url"]
    )

    if not isinstance(season_number, int) or isinstance(season_number, bool) or season_number < 1:
        return jsonify({"error": "Bad Request", "message": "season_number must be a positive integer."}), 400

    raw_title = data.get("title", existing["title"])
    if raw_title is None or (isinstance(raw_title, str) and not raw_title.strip()):
        title = f"Season {season_number}"
    elif isinstance(raw_title, str):
        title = raw_title.strip()
    else:
        return jsonify({"error": "Bad Request", "message": "title must be a string."}), 400

    if not isinstance(overview, str):
        return jsonify({"error": "Bad Request", "message": "overview must be a string."}), 400
    if cover_err:
        return jsonify({"error": "Bad Request", "message": cover_err}), 400

    db.execute(
        "UPDATE tv_seasons SET season_number = ?, title = ?, overview = ?, cover_url = ? WHERE id = ?",
        (season_number, title, overview.strip(), cover_url, season_id),
    )
    db.commit()

    show_row = db.execute("SELECT current_episode_id FROM tv_shows WHERE id = ?", (existing["show_id"],)).fetchone()
    updated = db.execute("SELECT * FROM tv_seasons WHERE id = ?", (season_id,)).fetchone()
    return jsonify(_season_to_dict(db, updated, current_episode_id=show_row["current_episode_id"] if show_row else None)), 200


@tv_seasons_bp.route("/api/tv_seasons/<int:season_id>", methods=["DELETE"])
def delete_season(season_id):
    """
    Delete a TV season and its episodes
    ---
    tags:
      - TV Seasons
    responses:
      204:
        description: Season deleted
      404:
        description: Season not found
    """
    db = get_db()
    existing = db.execute(
        "SELECT show_id, cover_url FROM tv_seasons WHERE id = ?", (season_id,)
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Season not found"}), 404

    delete_tv_season_media(
        existing["show_id"], season_id, existing["cover_url"]
    )
    db.execute(
        """
        UPDATE tv_shows SET current_episode_id = NULL
        WHERE id = ? AND current_episode_id IN (SELECT id FROM tv_episodes WHERE season_id = ?)
        """,
        (existing["show_id"], season_id),
    )
    db.execute("DELETE FROM tv_seasons WHERE id = ?", (season_id,))
    db.commit()
    return make_response("", 204)


# --- Video Upload & Byte-Range Streaming ---


@tv_seasons_bp.route("/api/tv_seasons/<int:season_id>/videos", methods=["POST"])
def upload_episode_video(season_id):
    """
    Upload a video file (any format & length) permanently into structured season folder
    ---
    tags:
      - TV Episodes
    consumes:
      - multipart/form-data
    responses:
      201:
        description: Video uploaded and prepared for playback
      400:
        description: Validation error
      404:
        description: Season not found
    """
    db = get_db()
    season_row = db.execute("SELECT id, show_id FROM tv_seasons WHERE id = ?", (season_id,)).fetchone()
    if season_row is None:
        return jsonify({"error": "Not Found", "message": "Season not found"}), 404

    uploaded = request.files.get("video") or request.files.get("file")
    show_id = season_row["show_id"]
    video_dir = get_episode_video_dir(show_id, season_id)
    result, err = process_uploaded_video(uploaded, video_dir, db_mod.VIDEOS_DIR)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400
    return jsonify(result), 201


@tv_seasons_bp.route("/videos/<path:subpath>", methods=["GET"])
def stream_video(subpath):
    """Stream stored video files with HTTP Byte-Range (206 Partial Content) support."""
    videos_root = os.path.realpath(db_mod.VIDEOS_DIR)
    candidate = os.path.realpath(os.path.join(videos_root, subpath))
    if candidate != videos_root and not candidate.startswith(videos_root + os.sep):
        return jsonify({"error": "Not Found", "message": "Video not found"}), 404
    if not os.path.isfile(candidate):
        return jsonify({"error": "Not Found", "message": "Video not found"}), 404
    return serve_range_file(candidate, request.headers.get("Range"))


# --- Episodes CRUD & Playback Progress ---


def _validate_episode_payload(data):
    if not isinstance(data, dict):
        return None, "Request body must be a JSON object."

    ep_num = data.get("episode_number")
    title = data.get("title")
    rating = data.get("rating")
    watched = data.get("watched", False)
    preview_url, prev_err = validate_cover_url(data.get("preview_url"))
    web_url, web_err = validate_web_url(data.get("web_url"))
    video_url, vid_err = _validate_video_url(data.get("video_url"))
    original_video_path = data.get("original_video_path")
    duration_seconds = data.get("duration_seconds")

    if not isinstance(ep_num, int) or isinstance(ep_num, bool) or ep_num < 1:
        return None, "episode_number is required and must be a positive integer."
    if not isinstance(title, str) or not title.strip():
        return None, "title is required and must be a non-empty string."
    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return None, "rating must be a number if provided."
    if not isinstance(watched, bool):
        return None, "watched must be a boolean."
    if prev_err:
        return None, prev_err
    if web_err:
        return None, web_err
    if vid_err:
        return None, vid_err
    if original_video_path is not None and not isinstance(original_video_path, str):
        return None, "original_video_path must be a string."
    if duration_seconds is not None and (not isinstance(duration_seconds, (int, float)) or isinstance(duration_seconds, bool) or duration_seconds < 0):
        return None, "duration_seconds must be a non-negative number."

    return {
        "episode_number": ep_num,
        "title": title.strip(),
        "rating": float(rating) if rating is not None else None,
        "watched": watched,
        "preview_url": preview_url,
        "web_url": web_url,
        "video_url": video_url,
        "original_video_path": original_video_path.strip() if original_video_path else None,
        "duration_seconds": float(duration_seconds) if duration_seconds is not None else None,
    }, None


@tv_seasons_bp.route("/api/tv_seasons/<int:season_id>/episodes", methods=["POST"])
def create_episode(season_id):
    """
    Create an episode inside a season
    ---
    tags:
      - TV Episodes
    responses:
      201:
        description: Episode created
      400:
        description: Validation error
      404:
        description: Season not found
    """
    db = get_db()
    season_row = db.execute("SELECT id, show_id FROM tv_seasons WHERE id = ?", (season_id,)).fetchone()
    if season_row is None:
        return jsonify({"error": "Not Found", "message": "Season not found"}), 404

    data = request.get_json(silent=True) or {}
    clean, err = _validate_episode_payload(data)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400

    show_id = season_row["show_id"]
    cur = db.execute(
        """
        INSERT INTO tv_episodes (
            show_id, season_id, episode_number, title, rating, watched,
            preview_url, web_url, video_url, original_video_path, duration_seconds, last_position_seconds
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            show_id,
            season_id,
            clean["episode_number"],
            clean["title"],
            clean["rating"],
            int(clean["watched"]),
            clean["preview_url"],
            clean["web_url"],
            clean["video_url"],
            clean["original_video_path"],
            clean["duration_seconds"],
        ),
    )
    db.commit()

    show_row = db.execute("SELECT current_episode_id FROM tv_shows WHERE id = ?", (show_id,)).fetchone()
    ep_row = db.execute("SELECT * FROM tv_episodes WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(_episode_to_dict(ep_row, current_episode_id=show_row["current_episode_id"] if show_row else None)), 201


@tv_seasons_bp.route("/api/tv_episodes/<int:episode_id>", methods=["GET"])
def get_episode(episode_id):
    db = get_db()
    ep_row = db.execute("SELECT * FROM tv_episodes WHERE id = ?", (episode_id,)).fetchone()
    if ep_row is None:
        return jsonify({"error": "Not Found", "message": "Episode not found"}), 404
    show_row = db.execute("SELECT current_episode_id FROM tv_shows WHERE id = ?", (ep_row["show_id"],)).fetchone()
    return jsonify(_episode_to_dict(ep_row, current_episode_id=show_row["current_episode_id"] if show_row else None)), 200


@tv_seasons_bp.route("/api/tv_episodes/<int:episode_id>", methods=["PUT"])
def update_episode(episode_id):
    """
    Update an episode's details, rating, preview photo, or video
    ---
    tags:
      - TV Episodes
    responses:
      200:
        description: Episode updated
      400:
        description: Validation error
      404:
        description: Episode not found
    """
    db = get_db()
    existing = db.execute("SELECT * FROM tv_episodes WHERE id = ?", (episode_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Episode not found"}), 404

    data = request.get_json(silent=True) or {}
    clean, err = _validate_episode_payload(data)
    if err:
        return jsonify({"error": "Bad Request", "message": err}), 400

    # Reset saved resume timestamp only if the video file itself changed
    if clean["video_url"] != existing["video_url"] or clean["web_url"] != existing["web_url"]:
        next_pos = 0.0
    else:
        next_pos = float(existing["last_position_seconds"] or 0.0)

    db.execute(
        """
        UPDATE tv_episodes
        SET episode_number = ?, title = ?, rating = ?, watched = ?,
            preview_url = ?, web_url = ?, video_url = ?, original_video_path = ?,
            duration_seconds = ?, last_position_seconds = ?
        WHERE id = ?
        """,
        (
            clean["episode_number"],
            clean["title"],
            clean["rating"],
            int(clean["watched"]),
            clean["preview_url"],
            clean["web_url"],
            clean["video_url"],
            clean["original_video_path"],
            clean["duration_seconds"],
            next_pos,
            episode_id,
        ),
    )
    db.commit()

    show_row = db.execute("SELECT current_episode_id FROM tv_shows WHERE id = ?", (existing["show_id"],)).fetchone()
    ep_row = db.execute("SELECT * FROM tv_episodes WHERE id = ?", (episode_id,)).fetchone()
    return jsonify(_episode_to_dict(ep_row, current_episode_id=show_row["current_episode_id"] if show_row else None)), 200


@tv_seasons_bp.route("/api/tv_episodes/<int:episode_id>/progress", methods=["PATCH", "POST"])
def update_episode_progress(episode_id):
    """
    Save playback resume position and update the show's currently-watching star
    ---
    tags:
      - TV Episodes
    responses:
      200:
        description: Progress updated
      400:
        description: Validation error
      404:
        description: Episode not found
    """
    db = get_db()
    existing = db.execute("SELECT * FROM tv_episodes WHERE id = ?", (episode_id,)).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Episode not found"}), 404

    data = request.get_json(silent=True, force=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON object required."}), 400

    updates = []
    values = []

    if "last_position_seconds" in data:
        pos = data["last_position_seconds"]
        if pos is None or not isinstance(pos, (int, float)) or isinstance(pos, bool) or pos < 0:
            return jsonify({"error": "Bad Request", "message": "last_position_seconds must be >= 0."}), 400
        updates.append("last_position_seconds = ?")
        values.append(float(pos))

    if "duration_seconds" in data and data["duration_seconds"] is not None:
        dur = data["duration_seconds"]
        if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur < 0:
            return jsonify({"error": "Bad Request", "message": "duration_seconds must be >= 0."}), 400
        updates.append("duration_seconds = ?")
        values.append(float(dur))

    if "watched" in data:
        watched = data["watched"]
        if not isinstance(watched, bool):
            return jsonify({"error": "Bad Request", "message": "watched must be a boolean."}), 400
        updates.append("watched = ?")
        values.append(int(watched))

    if updates:
        values.append(episode_id)
        db.execute(f"UPDATE tv_episodes SET {', '.join(updates)} WHERE id = ?", values)

    if "set_current" in data:
        if not isinstance(data["set_current"], bool):
            return jsonify({"error": "Bad Request", "message": "set_current must be a boolean."}), 400
        if data["set_current"]:
            db.execute("UPDATE tv_shows SET current_episode_id = ? WHERE id = ?", (episode_id, existing["show_id"]))
        else:
            db.execute(
                "UPDATE tv_shows SET current_episode_id = NULL WHERE id = ? AND current_episode_id = ?",
                (existing["show_id"], episode_id),
            )

    db.commit()
    show_row = db.execute("SELECT current_episode_id FROM tv_shows WHERE id = ?", (existing["show_id"],)).fetchone()
    ep_row = db.execute("SELECT * FROM tv_episodes WHERE id = ?", (episode_id,)).fetchone()
    return jsonify(_episode_to_dict(ep_row, current_episode_id=show_row["current_episode_id"] if show_row else None)), 200


@tv_seasons_bp.route("/api/tv_episodes/<int:episode_id>", methods=["DELETE"])
def delete_episode(episode_id):
    """
    Delete an episode from a season
    ---
    tags:
      - TV Episodes
    responses:
      204:
        description: Episode deleted
      404:
        description: Episode not found
    """
    db = get_db()
    existing = db.execute(
        "SELECT show_id, video_url, preview_url FROM tv_episodes WHERE id = ?",
        (episode_id,),
    ).fetchone()
    if existing is None:
        return jsonify({"error": "Not Found", "message": "Episode not found"}), 404

    delete_tv_episode_media(existing["video_url"], existing["preview_url"])
    db.execute(
        "UPDATE tv_shows SET current_episode_id = NULL WHERE id = ? AND current_episode_id = ?",
        (existing["show_id"], episode_id),
    )
    db.execute("DELETE FROM tv_episodes WHERE id = ?", (episode_id,))
    db.commit()
    return make_response("", 204)
