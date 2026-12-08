"""Create and seed movies.db (directors, movies, and tv_shows tables)."""

from db import DATABASE, ensure_db


def main():
    ensure_db(seed=True)
    print(f"Initialized database at {DATABASE}")


if __name__ == "__main__":
    main()
