"""Couche de persistance locale SQLite multi-profils (Spotify user_id) pour les listes, tokens OAuth et historique."""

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
                    user_id TEXT NOT NULL DEFAULT '',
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
                    genre_lvl2 TEXT DEFAULT '',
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

                CREATE TABLE IF NOT EXISTS spotify_accounts (
                    user_id TEXT PRIMARY KEY,
                    access_token TEXT NOT NULL,
                    refresh_token TEXT,
                    expires_at REAL NOT NULL,
                    scope TEXT DEFAULT '',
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
                    user_id TEXT NOT NULL DEFAULT '',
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

            # Migrations douces pour bases existantes
            track_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(library_tracks)").fetchall()
            }
            if "list_id" not in track_cols:
                conn.execute(
                    "ALTER TABLE library_tracks ADD COLUMN list_id INTEGER REFERENCES library_lists(id) ON DELETE CASCADE"
                )
            if "genre_lvl2" not in track_cols:
                conn.execute(
                    "ALTER TABLE library_tracks ADD COLUMN genre_lvl2 TEXT DEFAULT ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_library_list ON library_tracks(list_id)"
            )

            list_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(library_lists)").fetchall()
            }
            if "user_id" not in list_cols:
                conn.execute(
                    "ALTER TABLE library_lists ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_library_lists_user ON library_lists(user_id)"
            )

            pl_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(playlists)").fetchall()
            }
            if "user_id" not in pl_cols:
                conn.execute(
                    "ALTER TABLE playlists ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_playlists_user ON playlists(user_id)"
            )

            # Migration des anciennes entrées orphelines (avant multi-listes)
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
                        (user_id, name, source_type, source_ref, enabled, item_count, mapping_json, created_at, updated_at)
                    VALUES ('', ?, 'csv', ?, 1, ?, ?, ?, ?)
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

            # Migration de l'ancienne session unique spotify_auth vers spotify_accounts
            old_auth = conn.execute("SELECT * FROM spotify_auth WHERE id = 1").fetchone()
            if old_auth and (old_auth["user_id"] or "").strip():
                uid = old_auth["user_id"].strip()
                exists = conn.execute(
                    "SELECT 1 FROM spotify_accounts WHERE user_id = ?", (uid,)
                ).fetchone()
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO spotify_accounts
                            (user_id, access_token, refresh_token, expires_at, scope,
                             display_name, avatar_url, product, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            uid,
                            old_auth["access_token"],
                            old_auth["refresh_token"],
                            old_auth["expires_at"],
                            old_auth["scope"] or "",
                            old_auth["display_name"] or "",
                            old_auth["avatar_url"] or "",
                            old_auth["product"] or "",
                            old_auth["updated_at"],
                        ),
                    )
                # Rattache les anciennes listes/playlists sans propriétaire au compte migré
                conn.execute(
                    "UPDATE library_lists SET user_id = ? WHERE user_id = ''", (uid,)
                )
                conn.execute(
                    "UPDATE playlists SET user_id = ? WHERE user_id = ''", (uid,)
                )

    def claim_unowned_data(self, user_id: str) -> None:
        """Rattache au profil Spotify qui se connecte les éventuelles données importées avant connexion."""
        uid = (user_id or "").strip()
        if not uid:
            return
        with self.connect() as conn:
            conn.execute(
                "UPDATE library_lists SET user_id = ? WHERE user_id = ''", (uid,)
            )
            conn.execute(
                "UPDATE playlists SET user_id = ? WHERE user_id = ''", (uid,)
            )

    # ------------------------------------------------------------------
    # Multi-listes musicales (CSV + Playlists Spotify), scopées par user_id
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
        user_id: Optional[str] = None,
    ) -> int:
        now = _utc_now()
        clean_name = _clean_list_name(name)
        uid = (user_id or "").strip()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO library_lists
                    (user_id, name, source_type, source_ref, spotify_url, image_url,
                     enabled, item_count, mapping_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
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
        user_id: Optional[str] = None,
    ) -> bool:
        now = _utc_now()
        with self.connect() as conn:
            if user_id is not None:
                row = conn.execute(
                    "SELECT id FROM library_lists WHERE id = ? AND user_id = ?",
                    (list_id, user_id),
                ).fetchone()
            else:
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
                (list_id, artist, title, album, genre, genre_lvl2, year, rating, is_favorite, tags)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    list_id,
                    t["artist"],
                    t.get("title", ""),
                    t.get("album", ""),
                    t.get("genre", ""),
                    t.get("genre_lvl2", ""),
                    t.get("year", ""),
                    t.get("rating", ""),
                    1 if t.get("is_favorite") else 0,
                    t.get("tags", ""),
                )
                for t in tracks
            ],
        )

    def find_spotify_list_by_playlist_id(
        self, spotify_playlist_id: str, user_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        uid = (user_id or "").strip() if user_id is not None else None
        with self.connect() as conn:
            if uid is not None:
                row = conn.execute(
                    """
                    SELECT * FROM library_lists
                    WHERE source_type = 'spotify_playlist' AND source_ref = ? AND user_id = ?
                    """,
                    (spotify_playlist_id, uid),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM library_lists
                    WHERE source_type = 'spotify_playlist' AND source_ref = ?
                    """,
                    (spotify_playlist_id,),
                ).fetchone()
            return dict(row) if row else None

    def list_library_lists(self, user_id: Optional[str] = None) -> list[dict[str, Any]]:
        where_sql = ""
        params: list[Any] = []
        if user_id is not None:
            where_sql = "WHERE l.user_id = ?"
            params.append(user_id)

        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    l.*,
                    COUNT(t.id) AS actual_count,
                    COUNT(DISTINCT LOWER(t.artist)) AS unique_artists,
                    SUM(CASE WHEN t.is_favorite = 1 THEN 1 ELSE 0 END) AS favorites_count,
                    SUM(CASE WHEN t.title = '' AND t.album != '' THEN 1 ELSE 0 END) AS album_only_count
                FROM library_lists l
                LEFT JOIN library_tracks t ON t.list_id = l.id
                {where_sql}
                GROUP BY l.id
                ORDER BY l.created_at DESC, l.id DESC
                """,
                params,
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

    def get_library_list(
        self, list_id: int, user_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        for item in self.list_library_lists(user_id=user_id):
            if item["id"] == list_id:
                return item
        return None

    def update_library_list(
        self,
        list_id: int,
        *,
        enabled: Optional[bool] = None,
        name: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        now = _utc_now()
        with self.connect() as conn:
            if user_id is not None:
                row = conn.execute(
                    "SELECT * FROM library_lists WHERE id = ? AND user_id = ?",
                    (list_id, user_id),
                ).fetchone()
            else:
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
        return self.get_library_list(list_id, user_id=user_id)

    def delete_library_list(
        self, list_id: int, user_id: Optional[str] = None
    ) -> bool:
        with self.connect() as conn:
            if user_id is not None:
                cur = conn.execute(
                    "DELETE FROM library_lists WHERE id = ? AND user_id = ?",
                    (list_id, user_id),
                )
            else:
                cur = conn.execute("DELETE FROM library_lists WHERE id = ?", (list_id,))
            return cur.rowcount > 0

    def save_library(
        self,
        filename: str,
        mapping: dict[str, Optional[str]],
        tracks: list[dict[str, Any]],
        name: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> int:
        return self.create_library_list(
            name=name or _clean_list_name(filename),
            source_type="csv",
            source_ref=filename,
            tracks=tracks,
            mapping=mapping,
            enabled=True,
            user_id=user_id,
        )

    def clear_library(self, user_id: Optional[str] = None) -> None:
        with self.connect() as conn:
            if user_id is not None:
                conn.execute("DELETE FROM library_lists WHERE user_id = ?", (user_id,))
            else:
                conn.execute("DELETE FROM library_tracks")
                conn.execute("DELETE FROM library_lists")
                conn.execute("DELETE FROM library_meta")

    def get_library_meta(self, user_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        lists = self.list_library_lists(user_id=user_id)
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

    def get_all_library_tracks(
        self, *, enabled_only: bool = False, user_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        where_clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            where_clauses.append("l.user_id = ?")
            params.append(user_id)
        if enabled_only:
            where_clauses.append("l.enabled = 1")
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        sql = f"""
            SELECT
                t.id, t.list_id, l.name AS list_name, l.source_type AS list_source_type,
                t.artist, t.title, t.album, t.genre, t.genre_lvl2, t.year, t.rating, t.is_favorite, t.tags
            FROM library_tracks t
            JOIN library_lists l ON l.id = t.list_id
            {where_sql}
            ORDER BY l.id DESC, t.id ASC
        """

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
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
                    "genre_lvl2": r["genre_lvl2"] or "",
                    "year": r["year"] or "",
                    "rating": r["rating"] or "",
                    "is_favorite": bool(r["is_favorite"]),
                    "tags": r["tags"] or "",
                }
                for r in rows
            ]

    def get_enabled_library_tracks(
        self, user_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        return self.get_all_library_tracks(enabled_only=True, user_id=user_id)

    def search_library_tracks(
        self,
        query: str = "",
        limit: int = 100,
        offset: int = 0,
        list_id: Optional[int] = None,
        enabled_only: bool = False,
        user_id: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], int]:
        q = query.strip().lower()
        where_clauses: list[str] = []
        params: list[Any] = []

        if user_id is not None:
            where_clauses.append("l.user_id = ?")
            params.append(user_id)

        if list_id is not None:
            where_clauses.append("t.list_id = ?")
            params.append(list_id)
        elif enabled_only:
            where_clauses.append("l.enabled = 1")

        if q:
            like = f"%{q}%"
            where_clauses.append(
                "(LOWER(t.artist) LIKE ? OR LOWER(t.title) LIKE ? OR LOWER(t.album) LIKE ? "
                "OR LOWER(t.genre) LIKE ? OR LOWER(t.genre_lvl2) LIKE ? "
                "OR LOWER(t.tags) LIKE ? OR LOWER(l.name) LIKE ?)"
            )
            params.extend([like, like, like, like, like, like, like])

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
                    t.artist, t.title, t.album, t.genre, t.genre_lvl2, t.year, t.rating, t.is_favorite, t.tags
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
                        "genre_lvl2": r["genre_lvl2"] or "",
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
    # Authentification Spotify multi-comptes & OAuth State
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
        uid = (user_id or "").strip()
        existing = self.get_spotify_auth(user_id=uid if uid else None)
        if not uid and existing:
            uid = (existing.get("user_id") or "").strip()

        effective_refresh = refresh_token or (
            existing.get("refresh_token") if existing else None
        )
        effective_name = display_name or (
            existing.get("display_name", "") if existing else ""
        )
        effective_avatar = avatar_url or (
            existing.get("avatar_url", "") if existing else ""
        )
        effective_product = product or (existing.get("product", "") if existing else "")
        effective_scope = scope or (existing.get("scope", "") if existing else "")
        now = _utc_now()

        with self.connect() as conn:
            if uid:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO spotify_accounts
                        (user_id, access_token, refresh_token, expires_at, scope,
                         display_name, avatar_url, product, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        access_token,
                        effective_refresh,
                        expires_at,
                        effective_scope,
                        effective_name,
                        effective_avatar,
                        effective_product,
                        now,
                    ),
                )
            # Garde aussi la table legacy à jour pour compatibilité rétroactive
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
                    uid,
                    effective_name,
                    effective_avatar,
                    effective_product,
                    now,
                ),
            )

    def get_spotify_auth(self, user_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            if user_id:
                row = conn.execute(
                    "SELECT * FROM spotify_accounts WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                return dict(row) if row else None
            row = conn.execute("SELECT * FROM spotify_auth WHERE id = 1").fetchone()
            return dict(row) if row else None

    def clear_spotify_auth(self, user_id: Optional[str] = None) -> None:
        with self.connect() as conn:
            if user_id:
                conn.execute(
                    "DELETE FROM spotify_accounts WHERE user_id = ?", (user_id,)
                )
            else:
                conn.execute("DELETE FROM spotify_auth")

    # ------------------------------------------------------------------
    # Playlists & Historique de chat, scopés par user_id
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
        user_id: Optional[str] = None,
    ) -> int:
        now = _utc_now()
        uid = (user_id or "").strip()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO playlists (
                    user_id, spotify_playlist_id, spotify_url, name, description, is_public,
                    prompt, hybrid_mode, discovery_ratio,
                    tracks_json, not_found_json,
                    grounding_queries_json, grounding_sources_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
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

    def list_playlists(self, user_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if user_id is not None:
                rows = conn.execute(
                    "SELECT * FROM playlists WHERE user_id = ? ORDER BY updated_at DESC, id DESC",
                    (user_id,),
                ).fetchall()
            else:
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

    def get_playlist(
        self, playlist_id: int, user_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            if user_id is not None:
                r = conn.execute(
                    "SELECT * FROM playlists WHERE id = ? AND user_id = ?",
                    (playlist_id, user_id),
                ).fetchone()
            else:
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

    def delete_playlist(
        self, playlist_id: int, user_id: Optional[str] = None
    ) -> bool:
        with self.connect() as conn:
            if user_id is not None:
                cur = conn.execute(
                    "DELETE FROM playlists WHERE id = ? AND user_id = ?",
                    (playlist_id, user_id),
                )
            else:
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
