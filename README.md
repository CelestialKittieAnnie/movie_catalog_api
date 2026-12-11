# Classical Media Organizer (Movies, TV Shows, Books, Comics, Video Games & Music)

A Flask + SQLite + Swagger (`flasgger`) REST API and web library for managing **Movies**, **TV Shows**, **Books**, **Comics**, **Video Games**, and **Music**, with hierarchical TV seasons/episodes, built-in video playback, and interactive HTML views.

## Library Sections

### 🎬 Movies (`movies.db` — `directors` & `movies` tables, seeded from `movies_data.py`)
- `GET /movies` — List movies with director names (supports `?director=` and `?min_rating=`)
- `GET /movies/<movie_id>` and `GET /movies/<movie_id>/full` — Single movie and joined director details
- `GET /directors/<director_id>/movies` — All movies for a director
- `POST /movies` — Create a movie (accepts either `director_id` or `director` name)
- `PATCH /movies/<movie_id>` / `PUT /movies/<movie_id>` / `DELETE /movies/<movie_id>`

### 📺 TV Shows (`tv_shows_routes.py`, `tv_seasons_routes.py`, `movies.db` — seeded from `tv_shows_data.py`)
- `GET /tv_shows` — List all TV shows with computed season-average ratings, season/episode counts, and currently-watching episode (supports optional `?title=` and `?genre=` filters)
- `POST /tv_shows` — Create a TV show (`title`, `genre`, `year`)
- `GET /tv_shows/<show_id>` / `PUT /tv_shows/<show_id>` / `PATCH /tv_shows/<show_id>` / `DELETE /tv_shows/<show_id>`
- `GET /shows/<show_id>` & `GET /shows/<show_id>/seasons/<season_id>` — Dedicated TV Show & Season UI pages with card buttons, episode preview/video uploads (`videos/tv_shows/`), fullscreen resume player, and gold star tracking

### 📚 Books (`movies.db` — `books` table, seeded from `books_data.py`)
- `GET /books` (filterable by `title`, `author`, `year`), `GET /books/<book_id>`, `POST /books`, `PUT /books/<book_id>`, `DELETE /books/<book_id>`

### 💥 Comics, 🎮 Video Games & 🎵 Music (`media_routes.py`, `movies.db`)
- **Comics** (`comic_volumes_routes.py`, `comics_data.py`): Comic Series cards (`GET/POST /comics`, `/comics_series/<series_id>`) containing rated Volumes uploaded in `CBZ`, `CBR`, `PDF`, or `EPUB` (`comics_files/series_<id>/`) with auto-computed series ratings, built-in fullscreen page-flipper reader, page resume, and automatic gold-star tracking
- **Video Games** (`video_games_data.py`): `GET/POST /video_games`, `GET/PUT/PATCH/DELETE /video_games/<id>` (fields: `title`, `developer`, `year`, `played`, `rating`)
- **Music** (`music_data.py`): `GET/POST /music`, `GET/PUT/PATCH/DELETE /music/<id>` (fields: `title`, `artist`, `year`, `listened`, `rating`)

### Interactive Web UI & API Docs
- `GET /` — Serves `index.html` with **Movies**, **TV Shows**, **Books**, **Comics**, **Video Games**, and **Music** sections (uncluttered `All` view, self-contained category tabs with card-sized `+` buttons, pop-up modals for Add/Edit, and collection cards with average rating borders)
- `GET /collections/<id>` & `GET /collections/<id>/subcollections/<sub_id>` — Serves `collection.html` for managing items and splitting them into subcollections across all 6 categories
- `GET/POST /api/collections`, `GET/PUT/DELETE /api/collections/<id>`, `POST /api/collections/<id>/subcollections`, `GET/PUT/DELETE /api/subcollections/<sub_id>` — Collections & Subcollections REST APIs
- `POST /api/covers/<category>` & `GET /covers/<category>/<filename>` — Uploads and serves permanently saved cover art under `covers/<category>/` (`movies`, `tv_shows`, `tv_seasons`, `tv_episodes`, `books`, `comics`, `comic_volumes`, `video_games`, `music`, `collections`)
- `GET /add` — Serves `add_movie.html`
- `/apidocs` — Swagger UI grouped by category, Collections, TV Seasons, TV Episodes, and Covers

## Setup & Run

1. Create/activate a virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. Database (`movies.db`) & Live `.py` Sync:
   - `movies.db` automatically initializes missing tables and diff-syncs changes saved in `movies_data.py`, `tv_shows_data.py`, `books_data.py`, `comics_data.py`, `video_games_data.py`, and `music_data.py` (while preserving additions, edits, and deletions made via the web UI or API endpoints). You can also initialize it manually with:
     ```bash
     python init_db.py
     ```
3. Start the server (defaults to port `5001` to avoid macOS AirPlay Receiver on port `5000`, or set `PORT=5000`):
   ```bash
   python app.py
   ```
   Then open `http://127.0.0.1:5001` (or `http://127.0.0.1:5001/apidocs` for Swagger UI).
