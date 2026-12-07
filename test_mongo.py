import os
from pymongo import MongoClient

client = MongoClient(os.environ["MONGODB_URI"])

db = client["movie_db"]          # choose a database
movies = db["movies"]            # choose a collection

delete_result = movies.delete_one({"title": "The Matrix"})
print("Deleted count:", delete_result.deleted_count)

doc_after_delete = movies.find_one({"title": "The Matrix"})
print("After delete:", doc_after_delete)
