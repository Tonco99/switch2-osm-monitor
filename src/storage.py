from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

DB_PATH = Path("data/tracker.db")
MAX_DB_HISTORY_PER_ASIN = 200


def load_dotenv(path: str | Path = ".env") -> None:
    """Carica variabili da .env senza sovrascrivere quelle già presenti nell'ambiente."""
    env_file = Path(path)
    if not env_file.exists():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = val


class TrackerDB:
    def __init__(self, path: str | Path = DB_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def __enter__(self) -> TrackerDB:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS query_cursors (
                    pid TEXT NOT NULL,
                    store TEXT NOT NULL,
                    idx INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (pid, store)
                );
                CREATE TABLE IF NOT EXISTS discovery_log (
                    pid TEXT NOT NULL,
                    store TEXT NOT NULL,
                    last_ts REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (pid, store)
                );
                CREATE TABLE IF NOT EXISTS asin_stats (
                    pid TEXT NOT NULL,
                    store TEXT NOT NULL,
                    asin TEXT NOT NULL,
                    last_attempt REAL NOT NULL DEFAULT 0,
                    no_price INTEGER NOT NULL DEFAULT 0,
                    last_price REAL,
                    PRIMARY KEY (pid, store, asin)
                );
                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pid TEXT NOT NULL,
                    store TEXT NOT NULL,
                    asin TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    price REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_history_lookup
                    ON price_history (pid, store, asin, id);
                CREATE TABLE IF NOT EXISTS cookies (
                    store TEXT PRIMARY KEY,
                    cookies_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )

    # --- Metadati ---
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str | int | float) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO kv_meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    # --- Cursori query e discovery ---
    def get_query_idx(self, pid: str, store: str) -> int:
        row = self.conn.execute(
            "SELECT idx FROM query_cursors WHERE pid = ? AND store = ?",
            (pid, store.upper()),
        ).fetchone()
        return int(row["idx"]) if row else 0

    def set_query_idx(self, pid: str, store: str, idx: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO query_cursors(pid, store, idx) VALUES(?, ?, ?) "
                "ON CONFLICT(pid, store) DO UPDATE SET idx = excluded.idx",
                (pid, store.upper(), int(idx)),
            )

    def get_last_discovery(self, pid: str, store: str) -> float:
        row = self.conn.execute(
            "SELECT last_ts FROM discovery_log WHERE pid = ? AND store = ?",
            (pid, store.upper()),
        ).fetchone()
        return float(row["last_ts"]) if row else 0.0

    def set_last_discovery(self, pid: str, store: str, ts: float) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO discovery_log(pid, store, last_ts) VALUES(?, ?, ?) "
                "ON CONFLICT(pid, store) DO UPDATE SET last_ts = excluded.last_ts",
                (pid, store.upper(), float(ts)),
            )

    # --- Statistiche ASIN ---
    def get_asin_stat(self, pid: str, store: str, asin: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM asin_stats WHERE pid = ? AND store = ? AND asin = ?",
            (pid, store.upper(), asin.upper()),
        ).fetchone()
        return dict(row) if row else None

    def get_all_asin_stats(self) -> dict[tuple[str, str, str], dict]:
        rows = self.conn.execute("SELECT * FROM asin_stats").fetchall()
        return {(r["pid"], r["store"], r["asin"]): dict(r) for r in rows}

    def record_attempt(
        self,
        pid: str,
        store: str,
        asin: str,
        now_ts: float,
        price: float | None,
    ) -> dict:
        st = store.upper()
        code = asin.upper()
        prev = self.get_asin_stat(pid, st, code) or {}
        has_price = price is not None
        no_price = 0 if has_price else int(prev.get("no_price") or 0) + 1
        last_price = float(price) if has_price else (None if no_price >= 2 else prev.get("last_price"))

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO asin_stats(pid, store, asin, last_attempt, no_price, last_price)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(pid, store, asin) DO UPDATE SET
                    last_attempt = excluded.last_attempt,
                    no_price = excluded.no_price,
                    last_price = excluded.last_price
                """,
                (pid, st, code, float(now_ts), no_price, last_price),
            )
        return {
            "pid": pid,
            "store": st,
            "asin": code,
            "last_attempt": float(now_ts),
            "no_price": no_price,
            "last_price": last_price,
        }

    # --- Storico Prezzi ---
    def append_price(self, pid: str, store: str, asin: str, checked_at: str, price: float) -> None:
        st = store.upper()
        code = asin.upper()
        last = self.conn.execute(
            "SELECT price FROM price_history WHERE pid = ? AND store = ? AND asin = ? ORDER BY id DESC LIMIT 1",
            (pid, st, code),
        ).fetchone()
        if last and abs(float(last["price"]) - float(price)) < 0.01:
            return
        with self.conn:
            self.conn.execute(
                "INSERT INTO price_history(pid, store, asin, checked_at, price) VALUES(?, ?, ?, ?, ?)",
                (pid, st, code, checked_at, float(price)),
            )
            self.conn.execute(
                """
                DELETE FROM price_history
                WHERE pid = ? AND store = ? AND asin = ?
                  AND id NOT IN (
                      SELECT id FROM price_history
                      WHERE pid = ? AND store = ? AND asin = ?
                      ORDER BY id DESC LIMIT ?
                  )
                """,
                (pid, st, code, pid, st, code, MAX_DB_HISTORY_PER_ASIN),
            )

    def get_recent_history(self, pid: str, store: str, asin: str, limit: int = 12) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT checked_at, price FROM price_history
            WHERE pid = ? AND store = ? AND asin = ?
            ORDER BY id DESC LIMIT ?
            """,
            (pid, store.upper(), asin.upper(), limit),
        ).fetchall()
        return [{"t": r["checked_at"], "p": float(r["price"])} for r in reversed(rows)]

    # --- Cookie Jar ---
    def load_cookies(self, store: str, max_age_sec: int = 12 * 3600, now_ts: float = 0.0) -> dict[str, str]:
        row = self.conn.execute(
            "SELECT cookies_json, updated_at FROM cookies WHERE store = ?",
            (store.upper(),),
        ).fetchone()
        if not row:
            return {}
        if now_ts and (now_ts - float(row["updated_at"])) > max_age_sec:
            return {}
        try:
            data = json.loads(row["cookies_json"])
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def save_cookies(self, store: str, cookies_dict: dict[str, str], now_ts: float) -> None:
        if not cookies_dict:
            return
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO cookies(store, cookies_json, updated_at) VALUES(?, ?, ?)
                ON CONFLICT(store) DO UPDATE SET
                    cookies_json = excluded.cookies_json,
                    updated_at = excluded.updated_at
                """,
                (store.upper(), json.dumps(cookies_dict), float(now_ts)),
            )

    def clear_cookies(self, store: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM cookies WHERE store = ?", (store.upper(),))

    # --- Garbage Collection ---
    def gc(self, valid_pids: set[str], valid_triples: set[tuple[str, str, str]]) -> None:
        with self.conn:
            if not valid_pids:
                self.conn.execute("DELETE FROM query_cursors")
                self.conn.execute("DELETE FROM discovery_log")
                self.conn.execute("DELETE FROM asin_stats")
                self.conn.execute("DELETE FROM price_history")
                return

            placeholders = ",".join("?" for _ in valid_pids)
            pids_tuple = tuple(valid_pids)
            self.conn.execute(f"DELETE FROM query_cursors WHERE pid NOT IN ({placeholders})", pids_tuple)
            self.conn.execute(f"DELETE FROM discovery_log WHERE pid NOT IN ({placeholders})", pids_tuple)

            for row in self.conn.execute("SELECT pid, store, asin FROM asin_stats").fetchall():
                triple = (row["pid"], row["store"], row["asin"])
                if triple not in valid_triples:
                    self.conn.execute(
                        "DELETE FROM asin_stats WHERE pid = ? AND store = ? AND asin = ?",
                        triple,
                    )
                    self.conn.execute(
                        "DELETE FROM price_history WHERE pid = ? AND store = ? AND asin = ?",
                        triple,
                    )