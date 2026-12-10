"""panel.sqlite: sessions, one-time login links, login attempts, audit record and a few settings.

Everything in here is derived or replaceable: deleting the file signs everyone out and forgets the password,
and `aipb panel login-link` sets a new one. Nothing secret is stored in clear: session ids and link tokens are
kept as SHA-256 hashes, the password as a scrypt hash. The file is 0600."""
from __future__ import annotations

import os
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    id_hash TEXT PRIMARY KEY, created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL,
    ip TEXT NOT NULL, agent TEXT NOT NULL, via_link INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS links (id_hash TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY, fails INTEGER NOT NULL, until REAL NOT NULL, last REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, session TEXT NOT NULL, ip TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL);
"""


class DB:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.chmod(path + suffix, 0o600)

    def run(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args)

    def one(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def all(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def get(self, key: str, default=None):
        row = self.one("SELECT v FROM kv WHERE k=?", (key,))
        return row["v"] if row else default

    def put(self, key: str, value: str) -> None:
        self.run("INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))

    def close(self) -> None:
        with self.lock:
            self.conn.close()
