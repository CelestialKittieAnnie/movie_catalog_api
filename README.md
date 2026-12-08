# Media Catalog API (Movies, TV Shows & Books)

A Flask + SQLite + Swagger (`flasgger`) REST API and web catalog for managing **Movies**, **TV Shows**, and **Books**, with interactive HTML views and an optional MongoDB check script.

## Catalog Sections

### 🎬 Movies (`movies.db` — `directors` & `movies` tables, seeded from `movies_data.py`)
- `GET /movies` — List movies with director names (supports `?director=` and `?min_rating=`)
- `GET /movies/<movie_id>` and `GET /movies/<movie_id>/full` — Single movie and joined director details
- `GET /directors/<director_id>/movies` — All movies for a director
- `POST /movies` — Create a movie (accepts either `director_id` or `director` name)
- `PATCH /movies/<movie_id>` / `PUT /movies/<movie_id>` / `DELETE /movies/<movie_id>`

### 📺 TV Shows (`tv_shows_routes.py`, `movies.db` — `tv_shows` table, seeded from `tv_shows_data.py`)
- `GET /tv_shows` — List all TV shows (supports optional `?title=` and `?genre=` filters)
- `POST /tv_shows` — Create a TV show (`title`, `genre`, `year`, `rating`)
- `GET /tv_shows/<show_id>` — Retrieve a TV show by ID
- `PUT /tv_shows/<show_id>` — Replace a TV show's fields
- `PATCH /tv_shows/<show_id>` — Partially update a TV show
- `DELETE /tv_shows/<show_id>` — Delete a TV show by ID

### 📚 Books (`books_data.py`)
- `GET /books` (filterable by `title`, `author`, `year`), `GET /books/<book_id>`, `POST /books`, `PUT /books/<book_id>`, `DELETE /books/<book_id>`

### Interactive Web UI & API Docs
- `GET /` — Serves `index.html` with dedicated **Movies**, **TV Shows**, and **Books** catalog sections (section filter tabs, search, and TV show/book CRUD forms)
- `GET /add` — Serves `add_movie.html`
- `/apidocs` — Swagger UI grouped into **Movies**, **TV Shows**, and **Books** sections

## Setup & Run

1. Create/activate a virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. Database (`movies.db`):
   - `movies.db` is included in the repository and automatically initialized/seeded on app startup if missing, or you can run:
     ```bash
     python init_db.py
     ```
3. Optional MongoDB script (`test_mongo.py`):
   - Copy `.env.example` to `.env` and set `MONGODB_URI` (kept local and excluded via `.gitignore` so secrets are never pushed to GitHub).
4. Start the server:
   ```bash
   python app.py
   ```
