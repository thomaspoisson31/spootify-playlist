"""Couche de persistance locale SQLite pour les listes musicales (CSV & Spotify), tokens OAuth et historique."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from app.config import get_settings


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_list_name(raw_name: str) -> str:
    name = (raw_name or "").strip()
    if name.lower().endswith((".csv", ".tsv", ".txt")):
        name = name.rsplit(".", 1)[0].strip()
    return name or "Ma liste musicale"


class Database:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else get_settings().db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS library_meta (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    filename TEXT NOT NULL,
                    imported_at TEXT NOT NULL,
                    total_rows INTEGER NOT NULL,
                    mapping_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS library_lists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    source_type TEXT NOT NULL DEFAULT 'csv',
                    source_ref TEXT DEFAULT '',
                    spotify_url TEXT DEFAULT '',
                    image_url TEXT DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    item_count INTEGER NOT NULL DEFAULT 0,
                    mapping_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS library_tracks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    list_id INTEGER REFERENCES library_lists(id) ON DELETE CASCADE,
                    artist TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    album TEXT DEFAULT '',
                    genre TEXT DEFAULT '',
                    year TEXT DEFAULT '',
                    rating TEXT DEFAULT '',
                    is_favorite INTEGER DEFAULT 0,
                    tags TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_library_artist ON library_tracks(artist);
                CREATE INDEX IF NOT EXISTS idx_library_genre ON library_tracks(genre);

                CREATE TABLE IF NOT EXISTS spotify_auth (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    access_token TEXT NOT NULL,
                    refresh_token TEXT,
                    expires_at REAL NOT NULL,
                    scope TEXT DEFAULT '',
                    user_id TEXT DEFAULT '',
                    display_name TEXT DEFAULT '',
                    avatar_url TEXT DEFAULT '',
                    product TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS oauth_states (
                    state TEXT PRIMARY KEY,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    spotify_playlist_id TEXT,
                    spotify_url TEXT,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    is_public INTEGER DEFAULT 0,
                    prompt TEXT DEFAULT '',
                    hybrid_mode TEXT DEFAULT 'auto',
                    discovery_ratio INTEGER DEFAULT 50,
                    tracks_json TEXT NOT NULL DEFAULT '[]',
                    not_found_json TEXT NOT NULL DEFAULT '[]',
                    grounding_queries_json TEXT NOT NULL DEFAULT '[]',
                    grounding_sources_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    playlist_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    diff_json TEXT,
                    grounding_sources_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_chat_playlist ON chat_messages(playlist_id);
                """
            )

            # Migration douce si une base existante n'avait pas encore la colonne list_id
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(library_tracks)").fetchall()
            }
            if "list_id" not in cols:
                conn.execute(
                    "ALTER TABLE library_tracks ADD COLUMN list_id INTEGER REFERENCES library_lists(id) ON DELETE CASCADE"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_library_list ON library_tracks(list_id)"
            )

            # Migre les anciennes entrées orphelines (avant multi-listes) vers une première liste CSV active
            orphan_count = conn.execute(
                "SELECT COUNT(*) FROM library_tracks WHERE list_id IS NULL"
            ).fetchone()[0]
            if orphan_count > 0:
                meta = conn.execute("SELECT * FROM library_meta WHERE id = 1").fetchone()
                filename = meta["filename"] if meta else "Bibliothèque importée.csv"
                imported_at = meta["imported_at"] if meta else _utc_now()
                mapping_json = meta["mapping_json"] if meta else "{}"
                cur = conn.execute(
                    """
                    INSERT INTO library_lists
                        (name, source_type, source_ref, enabled, item_count, mapping_json, created_at, updated_at)
                    VALUES (?, 'csv', ?, 1, ?, ?, ?, ?)
                    """,
                    (
                        _clean_list_name(filename),
                        filename,
                        orphan_count,
                        mapping_json,
                        imported_at,
                        imported_at,
                    ),
                )
                migrated_list_id = int(cur.lastrowid)
                conn.execute(
                    "UPDATE library_tracks SET list_id = ? WHERE list_id IS NULL",
                    (migrated_list_id,),
                )

    # ------------------------------------------------------------------
    # Multi-listes musicales (CSV + Playlists Spotify)
    # ------------------------------------------------------------------

    def create_library_list(
        self,
        *,
        name: str,
        source_type: str,
        source_ref: str,
        tracks: list[dict[str, Any]],
        spotify_url: str = "",
        image_url: str = "",
        mapping: Optional[dict[str, Optional[str]]] = None,
        enabled: bool = True,
    ) -> int:
        now = _utc_now()
        clean_name = _clean_list_name(name)
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO library_lists
                    (name, source_type, source_ref, spotify_url, image_url,
                     enabled, item_count, mapping_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_name,
                    source_type,
                    source_ref,
                    spotify_url,
                    image_url,
                    1 if enabled else 0,
                    len(tracks),
                    json.dumps(mapping or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            list_id = int(cur.lastrowid)
            self._insert_tracks_for_list(conn, list_id, tracks)
            return list_id

    def replace_library_list_tracks(
        self,
        list_id: int,
        tracks: list[dict[str, Any]],
        *,
        name: Optional[str] = None,
        spotify_url: Optional[str] = None,
        image_url: Optional[str] = None,
    ) -> bool:
        now = _utc_now()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM library_lists WHERE id = ?", (list_id,)
            ).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM library_tracks WHERE list_id = ?", (list_id,))
            self._insert_tracks_for_list(conn, list_id, tracks)
            conn.execute(
                """
                UPDATE library_lists
                SET name = COALESCE(?, name),
                    spotify_url = COALESCE(?, spotify_url),
                    image_url = COALESCE(?, image_url),
                    item_count = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    name.strip() if name else None,
                    spotify_url,
                    image_url,
                    len(tracks),
                    now,
                    list_id,
                ),
            )
            return True

    def _insert_tracks_for_list(
        self, conn: sqlite3.Connection, list_id: int, tracks: list[dict[str, Any]]
    ) -> None:
        conn.executemany(
            """
            INSERT INTO library_tracks
                (list_id, artist, title, album, genre, year, rating, is_favorite, tags)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    list_id,
                    t["artist"],
                    t.get("title", ""),
                    t.get("album", ""),
                    t.get("genre", ""),
                    t.get("year", ""),
                    t.get("rating", ""),
                    1 if t.get("is_favorite") else 0,
                    t.get("tags", ""),
                )
                for t in tracks
            ],
        )

    def find_spotify_list_by_playlist_id(
        self, spotify_playlist_id: str
    ) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM library_lists
                WHERE source_type = 'spotify_playlist' AND source_ref = ?
                """,
                (spotify_playlist_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_library_lists(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    l.*,
                    COUNT(t.id) AS actual_count,
                    COUNT(DISTINCT LOWER(t.artist)) AS unique_artists,
                    SUM(CASE WHEN t.is_favorite = 1 THEN 1 ELSE 0 END) AS favorites_count,
                    SUM(CASE WHEN t.title = '' AND t.album != '' THEN 1 ELSE 0 END) AS album_only_count
                FROM library_lists l
                LEFT JOIN library_tracks t ON t.list_id = l.id
                GROUP BY l.id
                ORDER BY l.created_at DESC, l.id DESC
                """
            ).fetchall()
            result: list[dict[str, Any]] = []
            for r in rows:
                count = int(r["actual_count"] or 0)
                album_only = int(r["album_only_count"] or 0)
                result.append(
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "source_type": r["source_type"],
                        "source_ref": r["source_ref"] or "",
                        "spotify_url": r["spotify_url"] or "",
                        "image_url": r["image_url"] or "",
                        "enabled": bool(r["enabled"]),
                        "item_count": count,
                        "unique_artists": int(r["unique_artists"] or 0),
                        "favorites_count": int(r["favorites_count"] or 0),
                        "is_album_list": (count > 0 and album_only >= count * 0.5)
                        if r["source_type"] == "csv"
                        else False,
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
            return result

    def get_library_list(self, list_id: int) -> Optional[dict[str, Any]]:
        for item in self.list_library_lists():
            if item["id"] == list_id:
                return item
        return None

    def update_library_list(
        self,
        list_id: int,
        *,
        enabled: Optional[bool] = None,
        name: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        now = _utc_now()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM library_lists WHERE id = ?", (list_id,)
            ).fetchone()
            if not row:
                return None
            new_enabled = row["enabled"] if enabled is None else (1 if enabled else 0)
            new_name = row["name"] if name is None else name.strip()
            conn.execute(
                "UPDATE library_lists SET enabled = ?, name = ?, updated_at = ? WHERE id = ?",
                (new_enabled, new_name, now, list_id),
            )
        return self.get_library_list(list_id)

    def delete_library_list(self, list_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM library_lists WHERE id = ?", (list_id,))
            return cur.rowcount > 0

    def save_library(
        self,
        filename: str,
        mapping: dict[str, Optional[str]],
        tracks: list[dict[str, Any]],
        name: Optional[str] = None,
    ) -> int:
        """Ajoute une nouvelle liste CSV (active par défaut) sans écraser les autres listes."""
        return self.create_library_list(
            name=name or _clean_list_name(filename),
            source_type="csv",
            source_ref=filename,
            tracks=tracks,
            mapping=mapping,
            enabled=True,
        )

    def clear_library(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM library_tracks")
            conn.execute("DELETE FROM library_lists")
            conn.execute("DELETE FROM library_meta")

    def get_library_meta(self) -> Optional[dict[str, Any]]:
        lists = self.list_library_lists()
        if not lists:
            return None
        enabled_lists = [l for l in lists if l["enabled"]]
        total_rows = sum(l["item_count"] for l in enabled_lists)
        latest = lists[0]
        return {
            "filename": latest["source_ref"] or latest["name"],
            "imported_at": latest["updated_at"],
            "total_rows": total_rows,
            "mapping": {},
        }

    def get_all_library_tracks(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = """
            SELECT
                t.id, t.list_id, l.name AS list_name, l.source_type AS list_source_type,
                t.artist, t.title, t.album, t.genre, t.year, t.rating, t.is_favorite, t.tags
            FROM library_tracks t
            JOIN library_lists l ON l.id = t.list_id
        """
        if enabled_only:
            sql += " WHERE l.enabled = 1"
        sql += " ORDER BY l.id DESC, t.id ASC"

        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
            return [
                {
                    "id": r["id"],
                    "list_id": r["list_id"],
                    "list_name": r["list_name"],
                    "list_source_type": r["list_source_type"],
                    "artist": r["artist"],
                    "title": r["title"] or "",
                    "album": r["album"] or "",
                    "genre": r["genre"] or "",
                    "year": r["year"] or "",
                    "rating": r["rating"] or "",
                    "is_favorite": bool(r["is_favorite"]),
                    "tags": r["tags"] or "",
                }
                for r in rows
            ]

    def get_enabled_library_tracks(self) -> list[dict[str, Any]]:
        return self.get_all_library_tracks(enabled_only=True)

    def search_library_tracks(
        self,
        query: str = "",
        limit: int = 100,
        offset: int = 0,
        list_id: Optional[int] = None,
        enabled_only: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        q = query.strip().lower()
        where_clauses: list[str] = []
        params: list[Any] = []

        if list_id is not None:
            where_clauses.append("t.list_id = ?")
            params.append(list_id)
        elif enabled_only:
            where_clauses.append("l.enabled = 1")

        if q:
            like = f"%{q}%"
            where_clauses.append(
                "(LOWER(t.artist) LIKE ? OR LOWER(t.title) LIKE ? OR LOWER(t.album) LIKE ? "
                "OR LOWER(t.genre) LIKE ? OR LOWER(t.tags) LIKE ? OR LOWER(l.name) LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self.connect() as conn:
            total = conn.execute(
                f"""
                SELECT COUNT(*)
                FROM library_tracks t
                JOIN library_lists l ON l.id = t.list_id
                {where_sql}
                """,
                params,
            ).fetchone()[0]

            rows = conn.execute(
                f"""
                SELECT
                    t.id, t.list_id, l.name AS list_name, l.source_type AS list_source_type,
                    t.artist, t.title, t.album, t.genre, t.year, t.rating, t.is_favorite, t.tags
                FROM library_tracks t
                JOIN library_lists l ON l.id = t.list_id
                {where_sql}
                ORDER BY t.is_favorite DESC, t.id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

            return (
                [
                    {
                        "id": r["id"],
                        "list_id": r["list_id"],
                        "list_name": r["list_name"],
                        "list_source_type": r["list_source_type"],
                        "artist": r["artist"],
                        "title": r["title"] or "",
                        "album": r["album"] or "",
                        "genre": r["genre"] or "",
                        "year": r["year"] or "",
                        "rating": r["rating"] or "",
                        "is_favorite": bool(r["is_favorite"]),
                        "tags": r["tags"] or "",
                    }
                    for r in rows
                ],
                int(total),
            )

    # ------------------------------------------------------------------
    # Authentification Spotify & OAuth State
    # ------------------------------------------------------------------

    def save_oauth_state(self, state: str) -> None:
        now = time.time()
        with self.connect() as conn:
            conn.execute("DELETE FROM oauth_states WHERE created_at < ?", (now - 900,))
            conn.execute(
                "INSERT OR REPLACE INTO oauth_states (state, created_at) VALUES (?, ?)",
                (state, now),
            )

    def consume_oauth_state(self, state: str) -> bool:
        now = time.time()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state, created_at FROM oauth_states WHERE state = ?",
                (state,),
            ).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
            return (now - float(row["created_at"])) <= 900

    def save_spotify_auth(
        self,
        access_token: str,
        refresh_token: Optional[str],
        expires_at: float,
        scope: str = "",
        user_id: str = "",
        display_name: str = "",
        avatar_url: str = "",
        product: str = "",
    ) -> None:
        existing = self.get_spotify_auth()
        effective_refresh = refresh_token or (
            existing.get("refresh_token") if existing else None
        )
        effective_user_id = user_id or (existing.get("user_id", "") if existing else "")
        effective_name = display_name or (
            existing.get("display_name", "") if existing else ""
        )
        effective_avatar = avatar_url or (
            existing.get("avatar_url", "") if existing else ""
        )
        effective_product = product or (existing.get("product", "") if existing else "")
        effective_scope = scope or (existing.get("scope", "") if existing else "")

        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO spotify_auth
                    (id, access_token, refresh_token, expires_at, scope,
                     user_id, display_name, avatar_url, product, updated_at)
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    access_token,
                    effective_refresh,
                    expires_at,
                    effective_scope,
                    effective_user_id,
                    effective_name,
                    effective_avatar,
                    effective_product,
                    _utc_now(),
                ),
            )

    def get_spotify_auth(self) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM spotify_auth WHERE id = 1").fetchone()
            if not row:
                return None
            return dict(row)

    def clear_spotify_auth(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM spotify_auth")

    # ------------------------------------------------------------------
    # Playlists & Historique de chat
    # ------------------------------------------------------------------

    def create_playlist_record(
        self,
        *,
        spotify_playlist_id: Optional[str],
        spotify_url: Optional[str],
        name: str,
        description: str,
        is_public: bool,
        prompt: str,
        hybrid_mode: str,
        discovery_ratio: int,
        tracks: list[dict[str, Any]],
        not_found: list[dict[str, Any]],
        grounding_queries: list[str],
        grounding_sources: list[dict[str, str]],
    ) -> int:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO playlists (
                    spotify_playlist_id, spotify_url, name, description, is_public,
                    prompt, hybrid_mode, discovery_ratio,
                    tracks_json, not_found_json,
                    grounding_queries_json, grounding_sources_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    spotify_playlist_id,
                    spotify_url,
                    name,
                    description,
                    1 if is_public else 0,
                    prompt,
                    hybrid_mode,
                    discovery_ratio,
                    json.dumps(tracks, ensure_ascii=False),
                    json.dumps(not_found, ensure_ascii=False),
                    json.dumps(grounding_queries, ensure_ascii=False),
                    json.dumps(grounding_sources, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def update_playlist_record(
        self,
        playlist_id: int,
        *,
        spotify_playlist_id: Optional[str] = None,
        spotify_url: Optional[str] = None,
        name: str,
        description: str,
        is_public: bool,
        tracks: list[dict[str, Any]],
        not_found: list[dict[str, Any]],
        grounding_queries: list[str],
        grounding_sources: list[dict[str, str]],
    ) -> None:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE playlists
                SET spotify_playlist_id = COALESCE(?, spotify_playlist_id),
                    spotify_url = COALESCE(?, spotify_url),
                    name = ?,
                    description = ?,
                    is_public = ?,
                    tracks_json = ?,
                    not_found_json = ?,
                    grounding_queries_json = ?,
                    grounding_sources_json = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    spotify_playlist_id,
                    spotify_url,
                    name,
                    description,
                    1 if is_public else 0,
                    json.dumps(tracks, ensure_ascii=False),
                    json.dumps(not_found, ensure_ascii=False),
                    json.dumps(grounding_queries, ensure_ascii=False),
                    json.dumps(grounding_sources, ensure_ascii=False),
                    now,
                    playlist_id,
                ),
            )

    def list_playlists(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM playlists ORDER BY updated_at DESC, id DESC"
            ).fetchall()
            result: list[dict[str, Any]] = []
            for r in rows:
                tracks = json.loads(r["tracks_json"])
                not_found = json.loads(r["not_found_json"])
                result.append(
                    {
                        "id": r["id"],
                        "spotify_playlist_id": r["spotify_playlist_id"],
                        "spotify_url": r["spotify_url"],
                        "name": r["name"],
                        "description": r["description"] or "",
                        "is_public": bool(r["is_public"]),
                        "matched_count": len(tracks),
                        "not_found_count": len(not_found),
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
            return result

    def get_playlist(self, playlist_id: int) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            r = conn.execute(
                "SELECT * FROM playlists WHERE id = ?", (playlist_id,)
            ).fetchone()
            if not r:
                return None
            msg_rows = conn.execute(
                "SELECT * FROM chat_messages WHERE playlist_id = ? ORDER BY id ASC",
                (playlist_id,),
            ).fetchall()
            messages = [
                {
                    "id": m["id"],
                    "playlist_id": m["playlist_id"],
                    "role": m["role"],
                    "content": m["content"],
                    "diff": json.loads(m["diff_json"]) if m["diff_json"] else None,
                    "grounding_sources": json.loads(m["grounding_sources_json"] or "[]"),
                    "created_at": m["created_at"],
                }
                for m in msg_rows
            ]
            return {
                "id": r["id"],
                "spotify_playlist_id": r["spotify_playlist_id"],
                "spotify_url": r["spotify_url"],
                "name": r["name"],
                "description": r["description"] or "",
                "is_public": bool(r["is_public"]),
                "prompt": r["prompt"] or "",
                "hybrid_mode": r["hybrid_mode"] or "auto",
                "discovery_ratio": int(r["discovery_ratio"] or 50),
                "tracks": json.loads(r["tracks_json"]),
                "not_found": json.loads(r["not_found_json"]),
                "grounding_queries": json.loads(r["grounding_queries_json"] or "[]"),
                "grounding_sources": json.loads(r["grounding_sources_json"] or "[]"),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "messages": messages,
            }

    def delete_playlist(self, playlist_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
            return cur.rowcount > 0

    def add_chat_message(
        self,
        playlist_id: int,
        role: str,
        content: str,
        diff: Optional[dict[str, Any]] = None,
        grounding_sources: Optional[list[dict[str, str]]] = None,
    ) -> int:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO chat_messages
                    (playlist_id, role, content, diff_json, grounding_sources_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    playlist_id,
                    role,
                    content,
                    json.dumps(diff, ensure_ascii=False) if diff else None,
                    json.dumps(grounding_sources or [], ensure_ascii=False),
                    now,
                ),
            )
            return int(cur.lastrowid)
