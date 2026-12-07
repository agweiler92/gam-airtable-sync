"""Durable local journal. SQLite claims prevent concurrent apply attempts."""
import json,sqlite3
from pathlib import Path

class Journal:
    def __init__(self,path):
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path,timeout=30)
        self.db.execute('CREATE TABLE IF NOT EXISTS requests (key TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL)')
        self.db.commit()
    def get(self,key):
        row=self.db.execute('SELECT status,data FROM requests WHERE key=?',(key,)).fetchone()
        return {'status':row[0],**json.loads(row[1])} if row else None
    def claim(self,key):
        with self.db:
            cursor=self.db.execute("INSERT OR IGNORE INTO requests VALUES (?, 'applying', '{}')",(key,))
        return cursor.rowcount==1
    def save(self,key,status,**data):
        with self.db:
            self.db.execute('UPDATE requests SET status=?,data=? WHERE key=?',(status,json.dumps(data),key))
