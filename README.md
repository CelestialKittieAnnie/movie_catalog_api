# Movie Catalog API

A Flask + SQLite + Swagger (`flasgger`) REST API for managing movies, directors, and books, accompanied by lightweight HTML client pages and a MongoDB connection test script.

## Features

- **Movies REST Endpoints (SQLite-backed)**:
  - `GET /movies` (supports optional `?min_rating=` filtering, sorted by rating and title)
  - `GET /movies/<movie_id>` and `GET /movies/<movie_id>/full` (joined with `directors`)
  - `GET /directors/<director_id>/movies`
  - `POST /movies` (creates a movie linked to `director_id`)
  - `PATCH /movies/<movie_id>` (updates SQLite fields) and `PUT /movies/<movie_id>` (updates in-memory movie list)
  - `DELETE /movies/<movie_id>`
- **Books REST Endpoints (in-memory via `books_data.py`)**:
  - `GET /books` (filterable by `title`, `author`, `year`), `GET /books/<book_id>`, `POST /books`, `PUT /books/<book_id>`, `DELETE /books/<book_id>`
- **Interactive Web Views & Swagger Docs**:
  - `GET /` serves `index.html` (movie catalog browser with live director filter)
  - `GET /add` serves `add_movie.html` (form UI)
  - `/apidocs` serves interactive Swagger UI via Flasgger
- **MongoDB Check Script** (`test_mongo.py`) — Standalone script reading `MONGODB_URI` from environment variables via `pymongo`.

## Setup & Run

1. Install dependencies (Flask from `requirements.txt`, plus `flasgger` and `pymongo` if running `test_mongo.py`):
   ```bash
   pip install -r requirements.txt flasgger
   ```
2. Ensure `movies.db` exists in the project directory with `directors` and `movies` tables:
   ```sql
   CREATE TABLE directors (
       id INTEGER PRIMARY KEY,
       name TEXT NOT NULL
   );

   CREATE TABLE movies (
       id INTEGER PRIMARY KEY,
       title TEXT NOT NULL,
       year INTEGER NOT NULL,
       director_id INTEGER NOT NULL,
       watched INTEGER NOT NULL,
       rating REAL,
       FOREIGN KEY (director_id) REFERENCES directors(id)
   );
   ```
   *(Note: `.env` and `movies.db` are intentionally excluded via `.gitignore`.)*
3. Run the server:
   ```bash
   python app.py
   ```
