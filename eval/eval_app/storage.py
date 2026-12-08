import json
import sqlite3
from pathlib import Path

def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, case_id TEXT NOT NULL, payload TEXT NOT NULL)')
    return connection

def save_run(result, db_path):
    with connect(db_path) as connection:
        connection.execute('INSERT OR REPLACE INTO runs VALUES (?,?,?,?)', (result['id'], result['created_at'], result['case']['id'], json.dumps(result)))

def list_runs(db_path):
    with connect(db_path) as connection:
        return [json.loads(row[0]) for row in connection.execute('SELECT payload FROM runs ORDER BY created_at DESC')]
