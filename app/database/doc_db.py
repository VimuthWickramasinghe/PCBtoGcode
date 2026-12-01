"""
MongoDB-Compatible Document Database Engine.
Uses LocalDocDB (JSON document collections in storage/data/*.json) by default,
and seamlessly bridges to live MongoDB via pymongo when MONGO_URI is set to a
mongodb:// or mongodb+srv:// connection string and pymongo is installed.
"""
import os
import json
import time
import copy
import threading
from typing import Dict, Any, List, Optional


class LocalCollection:
    def __init__(self, name: str, file_path: str):
        self.name = name
        self.file_path = file_path
        self._lock = threading.RLock()
        self._docs: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        with self._lock:
            if os.path.isfile(self.file_path):
                try:
                    with open(self.file_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        self._docs = data if isinstance(data, list) else []
                except Exception:
                    self._docs = []
            else:
                self._docs = []

    def _save(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
            temp_path = self.file_path + f".tmp_{threading.get_ident()}_{time.time_ns()}"
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(self._docs, f, indent=2, ensure_ascii=False)
            os.replace(temp_path, self.file_path)

    def _match(self, doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
        if not query:
            return True
        for key, val in query.items():
            if key == "$or":
                if not any(self._match(doc, sub_q) for sub_q in val):
                    return False
                continue

            parts = key.split(".")
            curr = doc
            found = True
            for part in parts:
                if isinstance(curr, dict) and part in curr:
                    curr = curr[part]
                else:
                    found = False
                    break
            if not found:
                return False

            if isinstance(val, dict):
                if "$in" in val and curr not in val["$in"]:
                    return False
                if "$ne" in val and curr == val["$ne"]:
                    return False
            elif curr != val:
                return False
        return True

    def find(self, query: Optional[Dict[str, Any]] = None, sort: Optional[List[tuple]] = None) -> List[Dict[str, Any]]:
        with self._lock:
            self._load()
            q = query or {}
            results = [copy.deepcopy(doc) for doc in self._docs if self._match(doc, q)]
            if sort:
                for field, direction in reversed(sort):
                    reverse = (direction == -1)
                    results.sort(key=lambda d: str(d.get(field, "")), reverse=reverse)
            return results

    def find_one(self, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._load()
            for doc in self._docs:
                if self._match(doc, query):
                    return copy.deepcopy(doc)
            return None

    def insert_one(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._load()
            doc_copy = copy.deepcopy(doc)
            if "_id" not in doc_copy:
                doc_copy["_id"] = f"doc_{time.time_ns()}"
            if "created_at" not in doc_copy:
                doc_copy["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
            doc_copy["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")
            self._docs.append(doc_copy)
            self._save()
            return doc_copy

    @staticmethod
    def _apply_update(doc: Dict[str, Any], update: Dict[str, Any]):
        if "$set" in update:
            for k, v in update["$set"].items():
                parts = k.split(".")
                curr = doc
                for part in parts[:-1]:
                    if part not in curr or not isinstance(curr[part], dict):
                        curr[part] = {}
                    curr = curr[part]
                curr[parts[-1]] = copy.deepcopy(v)
        else:
            doc.update(copy.deepcopy(update))
        doc["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+05:30")

    def update_one(self, query: Dict[str, Any], update: Dict[str, Any]) -> bool:
        with self._lock:
            self._load()
            for doc in self._docs:
                if self._match(doc, query):
                    self._apply_update(doc, update)
                    self._save()
                    return True
            return False

    def update_many(self, query: Dict[str, Any], update: Dict[str, Any]) -> int:
        with self._lock:
            self._load()
            matched = 0
            for doc in self._docs:
                if self._match(doc, query):
                    self._apply_update(doc, update)
                    matched += 1
            if matched:
                self._save()
            return matched

    def delete_one(self, query: Dict[str, Any]) -> bool:
        with self._lock:
            self._load()
            initial_len = len(self._docs)
            self._docs = [doc for doc in self._docs if not self._match(doc, query)]
            if len(self._docs) != initial_len:
                self._save()
                return True
            return False

    def count_documents(self, query: Optional[Dict[str, Any]] = None) -> int:
        return len(self.find(query))

    def export_json(self) -> str:
        self._load()
        return json.dumps(self._docs, indent=2, ensure_ascii=False)


class LocalDocDB:
    """Manages document collections in storage/data/*.json or live MongoDB if configured."""
    def __init__(self, data_dir: str, mongo_uri: Optional[str] = None, db_name: str = "pcbtogcode_db"):
        self.data_dir = data_dir
        self.mongo_uri = mongo_uri
        self.db_name = db_name
        self._mongo_db = None
        os.makedirs(self.data_dir, exist_ok=True)
        self._collections: Dict[str, Any] = {}

        if mongo_uri and mongo_uri.startswith(("mongodb://", "mongodb+srv://")):
            try:
                import pymongo  # type: ignore
                client = pymongo.MongoClient(mongo_uri, serverSelectionTimeoutMS=2000)
                client.admin.command("ping")
                self._mongo_db = client[db_name]
            except Exception:
                self._mongo_db = None

    @property
    def backend_label(self) -> str:
        return f"MongoDB ({self.db_name})" if self._mongo_db is not None else "LocalDocDB (Mongo-Compatible JSON)"

    def get_collection(self, name: str):
        if self._mongo_db is not None:
            return self._mongo_db[name]
        if name not in self._collections:
            file_path = os.path.join(self.data_dir, f"{name}.json")
            self._collections[name] = LocalCollection(name, file_path)
        return self._collections[name]

    def __getitem__(self, name: str):
        return self.get_collection(name)
