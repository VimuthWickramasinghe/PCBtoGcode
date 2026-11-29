"""
Application Configuration & Environment Settings
"""
import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
STORAGE_DIR = os.path.join(BASE_DIR, "storage")
DATA_DIR = os.path.join(STORAGE_DIR, "data")
BUCKETS_DIR = os.path.join(STORAGE_DIR, "buckets")

PORT = int(os.environ.get("PORT", 9750))
HOST = os.environ.get("HOST", "0.0.0.0")

MONGO_URI = os.environ.get("MONGO_URI", None)
DB_NAME = os.environ.get("DB_NAME", "pcbtogcode_db")
