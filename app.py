import sqlite3
from flask import Flask, jsonify, send_from_directory, request, make_response
from flasgger import Swagger
from books_data import books
from movies_data import movies
from db import get_db, close_db, ensure_db
from tv_shows_routes import tv_shows_bp
import os

next_book_id = max((b["id"] for b in books), default=0) + 1
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["SWAGGER"] = {
    "title": "Media Catalog API",
    "uiversion": 3,
}
swagger = Swagger(app)
app.register_blueprint(tv_shows_bp)
app.teardown_appcontext(close_db)
ensure_db(seed=True)


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")

@app.route("/movies", methods=["GET"])
def get_movies():
    """
    Get all movies
    ---
    tags:
      - Movies
    parameters:
      - name: title
        in: query
        type: string
        required: false
        description: Filter movies by title
      - name: director
        in: query
        type: string
        required: false
        description: Filter movies by director name
      - name: year
        in: query
        type: integer
        required: false
        description: Filter movies by release year
      - name: watched
        in: query
        type: boolean
        required: false
        description: Filter movies by watched status (true or false)
      - name: min_rating
        in: query
        type: number
        required: false
        description: Filter movies by minimum rating (0.0 to 10.0)
    responses:
      200:
        description: A list of movies
        schema:
          type: array
          items:
            type: object
            properties:
              id:
                type: integer
              title:
                type: string
              director:
                type: string
              year:
                type: integer
              watched:
                type: boolean
              rating:
                type: number
        examples:
          application/json:
            - id: 1
              title: "The Lord of the Rings: The Fellowship of the Ring"
              director: "Peter Jackson"
              year: 2001
              watched: true
              rating: 8.8
   """
    db = get_db()
    raw_min = request.args.get("min_rating")
    director_filter = request.args.get("director")

    clauses = []
    params = []

    if raw_min is not None:
        try:
            min_rating = float(raw_min)
        except ValueError:
            return jsonify({"error": "Bad Request", "message": "min_rating must be a number."}), 400

        if min_rating < 0.0 or min_rating > 10.0:
            return jsonify({"error": "Bad Request", "message": "min_rating must be between 0.0 and 10.0."}), 400

        clauses.append("m.rating >= ?")
        params.append(min_rating)

    if director_filter:
        clauses.append("LOWER(d.name) LIKE ?")
        params.append(f"%{director_filter.strip().lower()}%")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cursor = db.execute(
        f"""
        SELECT m.*, d.name AS director
        FROM movies AS m
        LEFT JOIN directors AS d ON m.director_id = d.id
        {where}
        ORDER BY m.rating DESC, m.title ASC
        """,
        params,
    )

    rows = cursor.fetchall()

    movies_list = []
    for row in rows:
        movie = dict(row)
        # keep API contract: watched as true/false, not 0/1
        movie["watched"] = bool(movie["watched"])
        movies_list.append(movie)

    return jsonify(movies_list), 200


@app.route("/movies/<int:movie_id>", methods=["GET"])
def get_movie(movie_id):
    """
    Get Movie by ID
    ---
    tags:
      - Movies
    parameters:
      - name: movie_id
        in: path
        type: integer
        required: true
        description: The ID of the movie to retrieve
    responses:
      200:
        description: A specific movie
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
        examples:
          application/json:
            id: 1
            title: "The Lord of the Rings: The Fellowship of the Ring"
            director: "Peter Jackson"
            year: 2001
            watched: true
            rating: 8.8
      404:
        description: Movie not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Movie not found"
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
        return jsonify({"error": "Movie not found"}), 404

    movie = dict(row)
    movie["watched"] = bool(movie["watched"])
    return jsonify(movie)

@app.route("/movies/<int:movie_id>/full", methods=["GET"])
def get_movie_full(movie_id):
    db = get_db()
    row = db.execute(
        """
        SELECT
          m.id,
          m.title,
          m.year,
          m.watched,
          m.rating,
          d.id   AS director_id,
          d.name AS director_name
        FROM movies AS m
        JOIN directors AS d ON m.director_id = d.id
        WHERE m.id = ?
        """,
        (movie_id,),
    ).fetchone()

    if row is None:
        return jsonify({"error": "Movie not found"}), 404

    movie = {
        "id": row["id"],
        "title": row["title"],
        "year": row["year"],
        "watched": bool(row["watched"]),
        "rating": row["rating"],
        "director": {
            "id": row["director_id"],
            "name": row["director_name"],
        },
    }
    return jsonify(movie)

@app.route("/directors/<int:director_id>/movies", methods=["GET"])
def get_director_movies(director_id):
    db = get_db()

    director = db.execute(
        "SELECT id FROM directors WHERE id = ?",
        (director_id,),
    ).fetchone()

    if director is None:
        return jsonify({"error": "Director not found"}), 404

    rows = db.execute(
        "SELECT * FROM movies WHERE director_id = ?",
        (director_id,),
    ).fetchall()

    movies = []
    for row in rows:
        movie = dict(row)
        movie["watched"] = bool(movie["watched"])
        movies.append(movie)

    return jsonify(movies), 200

@app.route("/movies", methods=["POST"])
def create_movie():
    """
    Create a new movie
    ---
    tags:
      - Movies
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - director
            - year
            - watched
          properties:
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
    responses:
      201:
        description: The created movie
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
        examples:
          application/json:
            id: 4
            title: "Inception"
            director: "Christopher Nolan"
            year: 2010
            watched: false
            rating: 8.8
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Rating must be a number if provided."
   """
    data = request.get_json() or {}

    title = data.get("title")
    year = data.get("year")
    director_id = data.get("director_id")
    director_name = data.get("director")
    rating = data.get("rating")
    watched = data.get("watched", False)

    if not title or not isinstance(title, str):
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a string."}), 400

    if year is None or not isinstance(year, int) or isinstance(year, bool):
        return jsonify({"error": "Bad Request", "message": "Year is required and must be an integer."}), 400

    if director_id is not None:
        if not isinstance(director_id, int) or isinstance(director_id, bool):
            return jsonify({"error": "Bad Request", "message": "director_id must be an integer."}), 400
    elif not director_name or not isinstance(director_name, str) or not director_name.strip():
        return jsonify({"error": "Bad Request", "message": "director_id (integer) or director (string) is required."}), 400

    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return jsonify({"error": "Bad Request", "message": "Rating must be a number if provided."}), 400

    if not isinstance(watched, bool):
        return jsonify({"error": "Bad Request", "message": "Watched must be a boolean."}), 400

    conn = get_db()
    if director_id is None:
        clean_dir = director_name.strip()
        existing_dir = conn.execute(
            "SELECT id, name FROM directors WHERE LOWER(name) = LOWER(?)",
            (clean_dir,),
        ).fetchone()
        if existing_dir:
            director_id = existing_dir["id"]
            clean_dir = existing_dir["name"]
        else:
            dir_cur = conn.execute("INSERT INTO directors (name) VALUES (?)", (clean_dir,))
            director_id = dir_cur.lastrowid
    else:
        existing_dir = conn.execute(
            "SELECT name FROM directors WHERE id = ?", (director_id,)
        ).fetchone()
        clean_dir = existing_dir["name"] if existing_dir else None

    try:
        cursor = conn.execute(
            "INSERT INTO movies (title, year, director_id, watched, rating) VALUES (?, ?, ?, ?, ?)",
            (title, year, director_id, int(watched), rating),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        return (
            jsonify({
                "error": "Conflict",
                "message": "Movie violates a database constraint (duplicate or invalid director)."
            }),
            409,
        )

    new_id = cursor.lastrowid

    new_movie = {
        "id": new_id,
        "title": title,
        "year": year,
        "director_id": director_id,
        "director": clean_dir,
        "watched": bool(watched),
        "rating": rating,
    }

    return jsonify(new_movie), 201

@app.route("/movies/<int:movie_id>", methods=["PATCH"])
def patch_movie(movie_id):
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "Bad Request", "message": "JSON body required."}), 400

    updates = []
    values = []

    if "title" in data:
        title = data["title"]
        if not title or not isinstance(title, str):
            return jsonify({"error": "Bad Request", "message": "Title must be a non-empty string."}), 400
        updates.append("title = ?")
        values.append(title)

    if "year" in data:
        year = data["year"]
        if not isinstance(year, int) or isinstance(year, bool):
            return jsonify({"error": "Bad Request", "message": "Year must be an integer."}), 400
        updates.append("year = ?")
        values.append(year)

    if "director_id" in data:
        director_id = data["director_id"]
        if not isinstance(director_id, int) or isinstance(director_id, bool):
            return jsonify({"error": "Bad Request", "message": "director_id must be an integer."}), 400
        updates.append("director_id = ?")
        values.append(director_id)

    if "watched" in data:
        watched = data["watched"]
        if not isinstance(watched, bool):
            return jsonify({"error": "Bad Request", "message": "Watched must be a boolean."}), 400
        updates.append("watched = ?")
        values.append(int(watched))

    if "rating" in data:
        rating = data["rating"]
        if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
            return jsonify({"error": "Bad Request", "message": "Rating must be a number."}), 400
        updates.append("rating = ?")
        values.append(rating)

    if not updates:
        return jsonify({"error": "Bad Request", "message": "No valid fields provided to update."}), 400

    db = get_db()
    values.append(movie_id)
    query = f"UPDATE movies SET {', '.join(updates)} WHERE id = ?"
    try:
        cursor = db.execute(query, values)
        db.commit()
    except sqlite3.IntegrityError:
        return jsonify({
            "error": "Conflict",
            "message": "Movie violates a database constraint."
        }), 409
    except sqlite3.OperationalError:
        return jsonify({
            "error": "Internal Server Error",
            "message": "A database error occurred."
        }), 500

    if cursor.rowcount == 0:
        return jsonify({"error": "Movie not found"}), 404

    row = db.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
    movie = dict(row)
    movie["watched"] = bool(movie["watched"])

    return jsonify(movie), 200

@app.route("/movies/<int:movie_id>", methods=["PUT"])
def update_movie(movie_id):
    """
    Update a movie by ID
    ---
    tags:
      - Movies
    parameters:
      - name: movie_id
        in: path
        type: integer
        required: true
        description: The ID of the movie to update
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - director
            - year
            - watched
          properties:
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
    responses:
      200:
        description: The updated movie
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            director:
              type: string
            year:
              type: integer
            watched:
              type: boolean
            rating:
              type: number
        examples:
          application/json:
            id: 1
            title: "Inception"
            director: "Christopher Nolan"
            year: 2010
            watched: true
            rating: 8.8
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Title is required and must be a string."
      404:
        description: Movie not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Movie not found"
   """
    movie = next((m for m in movies if m["id"] == movie_id), None)
    if movie is None:
        return jsonify({"message": "Movie not found"}), 404

    data = request.get_json() or {}

    title = data.get("title")
    director = data.get("director")
    year = data.get("year")
    watched = data.get("watched")
    rating = data.get("rating")

    if not title or not isinstance(title, str):
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a string."}), 400

    if not director or not isinstance(director, str):
        return jsonify({"error": "Bad Request", "message": "Director is required and must be a string."}), 400

    if year is None or not isinstance(year, (int, float)) or isinstance(year, bool):
        return jsonify({"error": "Bad Request", "message": "Year is required and must be a number."}), 400

    if watched is None or not isinstance(watched, bool):
        return jsonify({"error": "Bad Request", "message": "Watched is required and must be a boolean."}), 400

    if rating is not None and (not isinstance(rating, (int, float)) or isinstance(rating, bool)):
        return jsonify({"error": "Bad Request", "message": "Rating must be a number if provided."}), 400

    movie["title"] = title
    movie["director"] = director
    movie["year"] = year
    movie["watched"] = watched
    movie["rating"] = rating
    return jsonify(movie), 200

@app.route("/movies/<int:movie_id>", methods=["DELETE"])
def delete_movie(movie_id):
    """
    Delete a movie by ID
    ---
    tags:
      - Movies
    parameters:
      - name: movie_id
        in: path
        type: integer
        required: true
        description: The ID of the movie to delete
    responses:
      204:
        description: Movie deleted successfully (no content returned)
      404:
        description: Movie not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Movie not found"
   """
    db = get_db()
    cursor = db.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
    db.commit()

    if cursor.rowcount == 0:
        return jsonify({"error": "Movie not found"}), 404

    return "", 204

@app.route("/add")
def add_movie_page():
    return send_from_directory(BASE_DIR, "add_movie.html")

@app.route("/books", methods=["GET"])
def get_books():
    """
    Get all books
    ---
    tags:
      - Books
    parameters:
      - name: title
        in: query
        type: string
        required: false
        description: Filter books by title
      - name: author
        in: query
        type: string
        required: false
        description: Filter books by author name
      - name: year
        in: query
        type: integer
        required: false
        description: Filter books by publication year
    responses:
      200:
        description: A list of books
        schema:
          type: array
          items:
            type: object
            properties:
              id:
                type: integer
              title:
                type: string
              author:
                type: string
              year:
                type: integer
        examples:
          application/json:
            - id: 1
              title: "Book 1"
              author: "Anna Ferrell"
              year: 2026
   """
    filtered_books = books

    title = request.args.get("title")
    author = request.args.get("author")
    year = request.args.get("year")

    if title is not None:
        filtered_books = [b for b in filtered_books if b["title"] == title]

    if author is not None:
        filtered_books = [b for b in filtered_books if b["author"] == author]

    if year is not None:
        filtered_books = [b for b in filtered_books if b["year"] == int(year)]

    return jsonify(filtered_books), 200

@app.route("/books/<int:book_id>", methods=["GET"])
def get_book(book_id):
    """
    Get a specific book by ID
    ---
    tags:
      - Books
    parameters:
      - name: book_id
        in: path
        type: integer
        required: true
        description: The ID of the book to retrieve
    responses:
      200:
        description: The requested book
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            author:
              type: string
            year:
              type: integer
        examples:
          application/json:
            id: 1
            title: "Book 1"
            author: "Anna Ferrell"
            year: 2026
      404:
        description: Book not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Book not found"
   """
    book = next((b for b in books if b["id"] == book_id), None)

    if book is None:
        return jsonify({"message": "Book not found"}), 404

    return jsonify(book)

@app.route("/books", methods=["POST"])
def create_book():

    """
    Create a new book
    ---
    tags:
      - Books
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - author
            - year
          properties:
            title:
              type: string
            author:
              type: string
            year:
              type: integer
    responses:
      201:
        description: The created book
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            author:
              type: string
            year:
              type: integer
        examples:
          application/json:
            id: 4
            title: "My New Book"
            author: "Anna Ferrell"
            year: 2026
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Title is required and must be a string."
   """
    
    global next_book_id

    data = request.get_json() or {}

    title = data.get("title")
    author = data.get("author")
    year = data.get("year")

    if not title or not isinstance(title, str):
        return jsonify({
            "error": "Bad Request",
            "message": "Title is required and must be a string."
        }), 400

    if not author or not isinstance(author, str):
        return jsonify({
            "error": "Bad Request",
            "message": "Author is required and must be a string."
        }), 400

    if year is None or not isinstance(year, (int, float)) or isinstance(year, bool):
        return jsonify({
            "error": "Bad Request",
            "message": "Year is required and must be a number."
        }), 400

    new_book = {
        "id": next_book_id,
        "title": title,
        "author": author,
        "year": year
    }
    next_book_id += 1
    books.append(new_book)

    return jsonify(new_book), 201

@app.route("/books/<int:book_id>", methods=["PUT"])
def update_book(book_id):
    """
    Update a book by ID
    ---
    tags:
      - Books
    parameters:
      - name: book_id
        in: path
        type: integer
        required: true
        description: The ID of the book to update
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - author
            - year
          properties:
            title:
              type: string
            author:
              type: string
            year:
              type: integer
    responses:
      200:
        description: The updated book
        schema:
          type: object
          properties:
            id:
              type: integer
            title:
              type: string
            author:
              type: string
            year:
              type: integer
        examples:
          application/json:
            id: 1
            title: "Updated Book Title"
            author: "Anna Ferrell"
            year: 2026
      400:
        description: Validation error - missing or invalid fields
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Bad Request"
            message: "Year is required and must be a number."
      404:
        description: Book not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Book not found"
   """
    book = next((b for b in books if b["id"] == book_id), None)
    if book is None:
        return jsonify({"message": "Book not found"}), 404

    data = request.get_json() or {}

    title = data.get("title")
    author = data.get("author")
    year = data.get("year")

    if not title or not isinstance(title, str):
        return jsonify({"error": "Bad Request", "message": "Title is required and must be a string."}), 400

    if not author or not isinstance(author, str):
        return jsonify({"error": "Bad Request", "message": "Author is required and must be a string."}), 400

    if year is None or not isinstance(year, (int, float)) or isinstance(year, bool):
        return jsonify({"error": "Bad Request", "message": "Year is required and must be a number."}), 400


    book["title"] = title
    book["author"] = author
    book["year"] = year

    return jsonify(book), 200

@app.route("/books/<int:book_id>", methods=["DELETE"])
def delete_book(book_id):
    """
    Delete a book by ID
    ---
    tags:
      - Books
    parameters:
      - name: book_id
        in: path
        type: integer
        required: true
        description: The ID of the book to delete
    responses:
      204:
        description: Book deleted successfully (no content returned)
      404:
        description: Book not found
        schema:
          type: object
          properties:
            error:
              type: string
            message:
              type: string
        examples:
          application/json:
            error: "Not Found"
            message: "Book not found"
   """
    book = next((b for b in books if b["id"] == book_id), None)

    if book is None:
        return jsonify({
            "error": "Not Found",
            "message": "Book not found"
        }), 404

    books.remove(book)
    return make_response("", 204)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    print(f"Starting Flask on http://127.0.0.1:{port} ...")
    app.run(debug=True, port=port)