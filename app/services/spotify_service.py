"""Service Spotify Web API : OAuth 2.0 (Authorization Code Flow), auto-refresh, recherche et playlists."""

from __future__ import annotations

import asyncio
import base64
import difflib
import re
import secrets
import time
import unicodedata
from typing import Any, Optional
from urllib.parse import urlencode

import httpx

from app.config import Settings, get_settings
from app.database import Database

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"
SPOTIFY_SCOPES = (
    "playlist-modify-private playlist-modify-public "
    "playlist-read-private playlist-read-collaborative"
)


class SpotifyServiceError(Exception):
    """Erreur métier explicite pour l'authentification et l'API Spotify."""

    def __init__(self, message: str, status_code: int = 502, code: str = "spotify_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def _normalize_match_text(text: str) -> str:
    """Normalise un titre ou un artiste pour calculer une similarité robuste."""
    cleaned = unicodedata.normalize("NFKD", text or "")
    cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
    cleaned = cleaned.lower()
    # Supprime les mentions "(feat. ...)", "[remastered ...]", "- Radio Edit"
    cleaned = re.sub(r"[\(\[].*?(feat\.?|ft\.?|remaster|deluxe|radio edit|version|bonus).*?[\)\]]", "", cleaned)
    cleaned = re.sub(r"\s*-\s*(remaster|radio edit|single version|album version).*$", "", cleaned)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _score_candidate(query_artist: str, query_title: str, item: dict[str, Any]) -> float:
    """Calcule un score de pertinence [0..1] entre le morceau demandé et un résultat Spotify."""
    q_artist = _normalize_match_text(query_artist)
    q_title = _normalize_match_text(query_title)

    cand_title = _normalize_match_text(item.get("name", ""))
    cand_artists_list = [
        _normalize_match_text(a.get("name", ""))
        for a in (item.get("artists") or [])
    ]
    cand_artists_joined = " ".join(cand_artists_list)

    title_ratio = difflib.SequenceMatcher(None, q_title, cand_title).ratio()
    if q_title and q_title in cand_title:
        title_ratio = max(title_ratio, 0.92)

    best_artist_ratio = 0.0
    for ca in cand_artists_list:
        r = difflib.SequenceMatcher(None, q_artist, ca).ratio()
        if q_artist and (q_artist in ca or ca in q_artist):
            r = max(r, 0.9)
        best_artist_ratio = max(best_artist_ratio, r)
    if cand_artists_joined:
        joined_r = difflib.SequenceMatcher(None, q_artist, cand_artists_joined).ratio()
        best_artist_ratio = max(best_artist_ratio, joined_r)

    popularity_bonus = (item.get("popularity") or 0) / 1000.0  # léger tie-breaker (+0..0.1)
    return (title_ratio * 0.58) + (best_artist_ratio * 0.42) + popularity_bonus


def _format_spotify_track(
    requested: dict[str, Any], item: dict[str, Any]
) -> dict[str, Any]:
    artists = [a.get("name", "") for a in (item.get("artists") or []) if a.get("name")]
    album = item.get("album") or {}
    images = album.get("images") or []
    image_url = images[-1]["url"] if len(images) >= 2 else (images[0]["url"] if images else None)
    if len(images) >= 2:
        # Prend une miniature de taille moyenne (~300px) pour un affichage net
        image_url = images[1]["url"]

    return {
        "artist": requested["artist"],
        "title": requested["title"],
        "source": requested.get("source", "discovery"),
        "reason": requested.get("reason", ""),
        "found": True,
        "spotify_uri": item.get("uri"),
        "spotify_id": item.get("id"),
        "spotify_url": (item.get("external_urls") or {}).get("spotify"),
        "spotify_name": item.get("name"),
        "spotify_artist": ", ".join(artists),
        "album_name": album.get("name"),
        "album_image": image_url,
        "duration_ms": item.get("duration_ms"),
        "preview_url": item.get("preview_url"),
    }


class SpotifyService:
    def __init__(
        self,
        db: Database,
        settings: Optional[Settings] = None,
        user_id: Optional[str] = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.user_id = user_id

    def _basic_auth_header(self) -> str:
        raw = f"{self.settings.spotify_client_id}:{self.settings.spotify_client_secret}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")

    def ensure_configured(self) -> None:
        if not self.settings.is_spotify_configured:
            raise SpotifyServiceError(
                "Les identifiants SPOTIFY_CLIENT_ID et SPOTIFY_CLIENT_SECRET ne sont pas configurés dans .env.",
                status_code=503,
                code="spotify_not_configured",
            )

    def build_authorize_url(self, *, force_dialog: bool = False) -> str:
        self.ensure_configured()
        state = secrets.token_urlsafe(24)
        self.db.save_oauth_state(state)

        params = {
            "client_id": self.settings.spotify_client_id,
            "response_type": "code",
            "redirect_uri": self.settings.spotify_redirect_uri,
            "scope": SPOTIFY_SCOPES,
            "state": state,
        }
        if force_dialog:
            params["show_dialog"] = "true"
        return f"{SPOTIFY_AUTH_URL}?{urlencode(params)}"

    async def exchange_code(self, code: str, state: str) -> dict[str, Any]:
        """Échange le code OAuth contre access_token + refresh_token et récupère le profil."""
        self.ensure_configured()
        if not state or not self.db.consume_oauth_state(state):
            raise SpotifyServiceError(
                "État OAuth invalide ou expiré. Relancez la connexion Spotify.",
                status_code=400,
                code="invalid_oauth_state",
            )

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                SPOTIFY_TOKEN_URL,
                headers={
                    "Authorization": self._basic_auth_header(),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.settings.spotify_redirect_uri,
                },
            )

        if resp.status_code != 200:
            detail = _extract_spotify_error(resp)
            raise SpotifyServiceError(
                f"Échec de l'échange OAuth Spotify ({resp.status_code}) : {detail}",
                status_code=400,
                code="oauth_exchange_failed",
            )

        payload = resp.json()
        access_token = payload["access_token"]
        refresh_token = payload.get("refresh_token")
        expires_in = int(payload.get("expires_in", 3600))
        expires_at = time.time() + expires_in
        scope = payload.get("scope", SPOTIFY_SCOPES)

        # Récupération du profil utilisateur
        profile = await self._fetch_me(access_token)
        profile_user_id = (profile.get("id") or "").strip()
        images = profile.get("images") or []
        avatar_url = images[0]["url"] if images else ""

        self.db.save_spotify_auth(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scope=scope,
            user_id=profile_user_id,
            display_name=profile.get("display_name") or profile_user_id or "Utilisateur Spotify",
            avatar_url=avatar_url,
            product=profile.get("product", ""),
        )
        if profile_user_id:
            self.user_id = profile_user_id
            # Rattache les listes CSV éventuellement importées avant la connexion
            self.db.claim_unowned_data(profile_user_id)
        return self.get_connection_status()

    async def _fetch_me(self, access_token: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{SPOTIFY_API_BASE}/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code == 200:
            return resp.json()
        return {}

    async def refresh_access_token(self) -> str:
        """Rafraîchit automatiquement le token Spotify expiré via le refresh_token."""
        self.ensure_configured()
        auth = self.db.get_spotify_auth(user_id=self.user_id)
        if not auth or not auth.get("refresh_token"):
            if self.user_id:
                self.db.clear_spotify_auth(user_id=self.user_id)
            else:
                self.db.clear_spotify_auth()
            raise SpotifyServiceError(
                "Session Spotify expirée et aucun refresh token disponible. Veuillez vous reconnecter à Spotify.",
                status_code=401,
                code="spotify_reauth_required",
            )

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                SPOTIFY_TOKEN_URL,
                headers={
                    "Authorization": self._basic_auth_header(),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": auth["refresh_token"],
                },
            )

        if resp.status_code != 200:
            if resp.status_code in (400, 401):
                if self.user_id:
                    self.db.clear_spotify_auth(user_id=self.user_id)
                else:
                    self.db.clear_spotify_auth()
                raise SpotifyServiceError(
                    "Votre autorisation Spotify a expiré ou a été révoquée. Veuillez vous reconnecter.",
                    status_code=401,
                    code="spotify_reauth_required",
                )
            raise SpotifyServiceError(
                f"Impossible de rafraîchir le token Spotify ({resp.status_code}).",
                status_code=502,
                code="spotify_refresh_failed",
            )

        payload = resp.json()
        new_access = payload["access_token"]
        new_refresh = payload.get("refresh_token") or auth["refresh_token"]
        expires_at = time.time() + int(payload.get("expires_in", 3600))
        scope = payload.get("scope", auth.get("scope", ""))

        self.db.save_spotify_auth(
            access_token=new_access,
            refresh_token=new_refresh,
            expires_at=expires_at,
            scope=scope,
            user_id=self.user_id or auth.get("user_id", ""),
        )
        return new_access

    async def get_valid_access_token(self) -> str:
        auth = self.db.get_spotify_auth(user_id=self.user_id)
        if not auth:
            raise SpotifyServiceError(
                "Aucun compte Spotify connecté. Cliquez sur « Connecter Spotify » pour créer des playlists.",
                status_code=401,
                code="spotify_not_connected",
            )
        # Rafraîchit proactivement 60 secondes avant expiration
        if time.time() >= float(auth["expires_at"]) - 60:
            return await self.refresh_access_token()
        return str(auth["access_token"])

    def get_connection_status(self) -> dict[str, Any]:
        auth = self.db.get_spotify_auth(user_id=self.user_id)
        if not auth:
            return {
                "configured": self.settings.is_spotify_configured,
                "connected": False,
                "can_read_playlists": False,
                "user": None,
                "token_expires_in": 0,
            }
        remaining = max(0, int(float(auth["expires_at"]) - time.time()))
        scope_tokens = set((auth.get("scope") or "").split())
        can_read = "playlist-read-private" in scope_tokens
        return {
            "configured": self.settings.is_spotify_configured,
            "connected": True,
            "can_read_playlists": can_read,
            "user": {
                "id": auth.get("user_id", ""),
                "display_name": auth.get("display_name") or auth.get("user_id", "Spotify"),
                "avatar_url": auth.get("avatar_url", ""),
                "product": auth.get("product", ""),
            },
            "scope": auth.get("scope", ""),
            "has_refresh_token": bool(auth.get("refresh_token")),
            "token_expires_in": remaining,
        }

    async def _api_request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> httpx.Response:
        """Exécute un appel Spotify API avec auto-refresh sur 401 et gestion propre du 429."""
        token = await self.get_valid_access_token()
        url = f"{SPOTIFY_API_BASE}{path}"
        own_client = client is None
        http = client or httpx.AsyncClient(timeout=20.0)

        try:
            refreshed = False
            for attempt in range(3):
                resp = await http.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    params=params,
                    json=json_body,
                )

                # Token expiré en vol -> rafraîchissement automatique puis retry immédiat
                if resp.status_code == 401 and not refreshed:
                    token = await self.refresh_access_token()
                    refreshed = True
                    continue

                # Quota / Rate limit Spotify (429)
                if resp.status_code == 429:
                    retry_after = int(resp.headers.get("Retry-After", "2") or "2")
                    if retry_after <= 6 and attempt < 2:
                        await asyncio.sleep(retry_after + 0.25)
                        continue
                    raise SpotifyServiceError(
                        f"Limite de requêtes Spotify atteinte (429). Réessayez dans {retry_after} seconde(s).",
                        status_code=429,
                        code="spotify_rate_limited",
                    )

                return resp

            return resp
        except httpx.TimeoutException as exc:
            raise SpotifyServiceError(
                "Délai d'attente dépassé lors de la communication avec Spotify.",
                status_code=504,
                code="spotify_timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise SpotifyServiceError(
                f"Erreur réseau lors de la communication avec Spotify : {exc}",
                status_code=502,
                code="spotify_network_error",
            ) from exc
        finally:
            if own_client:
                await http.aclose()

    async def search_track(
        self,
        requested: dict[str, Any],
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, Any]:
        """Recherche un morceau sur Spotify (requête précise puis fallback large avec scoring)."""
        artist = requested["artist"].strip()
        title = requested["title"].strip()

        clean_title_q = title.replace('"', "")
        clean_artist_q = artist.replace('"', "")
        queries = [
            f'track:"{clean_title_q}" artist:"{clean_artist_q}"',
            f"{clean_artist_q} {clean_title_q}",
        ]

        best_item: Optional[dict[str, Any]] = None
        best_score = 0.0

        for q in queries:
            resp = await self._api_request(
                "GET",
                "/search",
                params={"q": q, "type": "track", "limit": 5},
                client=client,
            )
            if resp.status_code != 200:
                continue

            items = ((resp.json().get("tracks") or {}).get("items")) or []
            for item in items:
                score = _score_candidate(artist, title, item)
                if score > best_score:
                    best_score = score
                    best_item = item

            if best_item and best_score >= 0.78:
                break

        if best_item and best_score >= 0.56:
            return _format_spotify_track(requested, best_item)

        return {
            "artist": artist,
            "title": title,
            "source": requested.get("source", "discovery"),
            "reason": requested.get("reason", ""),
            "found": False,
            "spotify_uri": None,
            "spotify_id": None,
            "spotify_url": None,
            "spotify_name": None,
            "spotify_artist": None,
            "album_name": None,
            "album_image": None,
            "duration_ms": None,
            "preview_url": None,
        }

    async def resolve_tracks(
        self,
        requested_tracks: list[dict[str, Any]],
        existing_cache: Optional[dict[tuple[str, str], dict[str, Any]]] = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Résout en parallèle contrôlée les URIs Spotify, en réutilisant le cache local si dispo."""
        cache = existing_cache or {}
        semaphore = asyncio.Semaphore(4)

        async with httpx.AsyncClient(timeout=20.0) as client:
            async def _resolve_one(track: dict[str, Any]) -> dict[str, Any]:
                key = (
                    _normalize_match_text(track["artist"]),
                    _normalize_match_text(track["title"]),
                )
                if key in cache:
                    cached = dict(cache[key])
                    cached["source"] = track.get("source", cached.get("source", "discovery"))
                    cached["reason"] = track.get("reason") or cached.get("reason", "")
                    return cached
                async with semaphore:
                    return await self.search_track(track, client=client)

            resolved = await asyncio.gather(*(_resolve_one(t) for t in requested_tracks))

        matched: list[dict[str, Any]] = []
        not_found: list[dict[str, Any]] = []
        seen_uris: set[str] = set()

        for item in resolved:
            if item.get("found") and item.get("spotify_uri"):
                uri = item["spotify_uri"]
                if uri not in seen_uris:
                    seen_uris.add(uri)
                    matched.append(item)
            else:
                not_found.append(item)

        return matched, not_found

    async def create_playlist_with_tracks(
        self,
        *,
        name: str,
        description: str,
        is_public: bool,
        uris: list[str],
    ) -> dict[str, str]:
        """Crée la playlist sur Spotify et y ajoute immédiatement tous les morceaux trouvés."""
        payload = {
            "name": name[:100],
            "description": description[:300],
            "public": bool(is_public),
        }

        # Endpoint moderne 2026 : POST /v1/me/playlists
        resp = await self._api_request("POST", "/me/playlists", json_body=payload)
        if resp.status_code == 404:
            auth = self.db.get_spotify_auth(user_id=self.user_id) or {}
            user_id = auth.get("user_id")
            if user_id:
                resp = await self._api_request(
                    "POST", f"/users/{user_id}/playlists", json_body=payload
                )

        if resp.status_code not in (200, 201):
            detail = _extract_spotify_error(resp)
            if resp.status_code == 403:
                raise SpotifyServiceError(
                    f"Permission refusée par Spotify (403) : {detail}. "
                    "Vérifiez que votre compte Spotify est autorisé dans le Developer Dashboard et reconnectez-vous.",
                    status_code=403,
                    code="spotify_forbidden",
                )
            raise SpotifyServiceError(
                f"Impossible de créer la playlist sur Spotify ({resp.status_code}) : {detail}",
                status_code=resp.status_code,
                code="spotify_create_failed",
            )

        data = resp.json()
        playlist_id = data["id"]
        playlist_url = (data.get("external_urls") or {}).get(
            "spotify", f"https://open.spotify.com/playlist/{playlist_id}"
        )

        if uris:
            await self.add_items_to_playlist(playlist_id, uris)

        return {"id": playlist_id, "url": playlist_url}

    async def add_items_to_playlist(self, playlist_id: str, uris: list[str]) -> None:
        """Ajoute des morceaux par lots de 100 via /items (avec fallback /tracks)."""
        for i in range(0, len(uris), 100):
            batch = uris[i : i + 100]
            resp = await self._api_request(
                "POST", f"/playlists/{playlist_id}/items", json_body={"uris": batch}
            )
            if resp.status_code == 404:
                resp = await self._api_request(
                    "POST", f"/playlists/{playlist_id}/tracks", json_body={"uris": batch}
                )
            if resp.status_code not in (200, 201):
                detail = _extract_spotify_error(resp)
                raise SpotifyServiceError(
                    f"La playlist a été créée mais l'ajout des morceaux a échoué ({resp.status_code}) : {detail}",
                    status_code=resp.status_code,
                    code="spotify_add_items_failed",
                )

    async def sync_existing_playlist(
        self,
        *,
        playlist_id: str,
        name: str,
        description: str,
        is_public: bool,
        uris: list[str],
    ) -> None:
        """Applique les modifications (ajouts, suppressions, remplacements, ordre) sur la playlist existante."""
        # 1) Met à jour le titre et la description
        meta_resp = await self._api_request(
            "PUT",
            f"/playlists/{playlist_id}",
            json_body={
                "name": name[:100],
                "description": description[:300],
                "public": bool(is_public),
            },
        )
        if meta_resp.status_code not in (200, 204):
            detail = _extract_spotify_error(meta_resp)
            raise SpotifyServiceError(
                f"Impossible de mettre à jour les informations de la playlist ({meta_resp.status_code}) : {detail}",
                status_code=meta_resp.status_code,
                code="spotify_update_meta_failed",
            )

        # 2) Remplace la liste des morceaux de manière atomique via PUT /playlists/{id}/items
        first_batch = uris[:100]
        replace_resp = await self._api_request(
            "PUT",
            f"/playlists/{playlist_id}/items",
            json_body={"uris": first_batch},
        )
        if replace_resp.status_code == 404:
            replace_resp = await self._api_request(
                "PUT",
                f"/playlists/{playlist_id}/tracks",
                json_body={"uris": first_batch},
            )
        if replace_resp.status_code not in (200, 201):
            detail = _extract_spotify_error(replace_resp)
            raise SpotifyServiceError(
                f"Impossible de synchroniser les morceaux sur Spotify ({replace_resp.status_code}) : {detail}",
                status_code=replace_resp.status_code,
                code="spotify_sync_items_failed",
            )

        if len(uris) > 100:
            await self.add_items_to_playlist(playlist_id, uris[100:])

    async def list_user_playlists(self, max_playlists: int = 200) -> list[dict[str, Any]]:
        """Récupère les playlists associées au profil Spotify connecté."""
        playlists: list[dict[str, Any]] = []
        offset = 0
        limit = 50

        async with httpx.AsyncClient(timeout=20.0) as client:
            while len(playlists) < max_playlists:
                resp = await self._api_request(
                    "GET",
                    "/me/playlists",
                    params={"limit": limit, "offset": offset},
                    client=client,
                )
                if resp.status_code == 403:
                    raise SpotifyServiceError(
                        "Autorisation de lecture des playlists manquante. Reconnectez votre compte Spotify pour autoriser l'accès à vos playlists.",
                        status_code=403,
                        code="spotify_missing_read_scope",
                    )
                if resp.status_code != 200:
                    detail = _extract_spotify_error(resp)
                    raise SpotifyServiceError(
                        f"Impossible de récupérer vos playlists Spotify ({resp.status_code}) : {detail}",
                        status_code=resp.status_code,
                        code="spotify_list_playlists_failed",
                    )

                body = resp.json()
                items = body.get("items") or []
                for pl in items:
                    if not isinstance(pl, dict) or not pl.get("id"):
                        continue
                    images = pl.get("images") or []
                    image_url = images[0]["url"] if images else ""
                    owner = pl.get("owner") or {}
                    tracks_obj = pl.get("items") or pl.get("tracks") or {}
                    track_count = (
                        int(tracks_obj.get("total", 0))
                        if isinstance(tracks_obj, dict)
                        else 0
                    )
                    playlists.append(
                        {
                            "id": pl["id"],
                            "name": pl.get("name") or "Playlist sans nom",
                            "description": pl.get("description") or "",
                            "public": pl.get("public"),
                            "collaborative": bool(pl.get("collaborative")),
                            "owner_name": owner.get("display_name") or owner.get("id") or "",
                            "track_count": track_count,
                            "spotify_url": (pl.get("external_urls") or {}).get("spotify", ""),
                            "image_url": image_url,
                        }
                    )

                if not body.get("next") or len(items) < limit:
                    break
                offset += limit

        return playlists[:max_playlists]

    async def fetch_playlist_items(
        self, playlist_id: str, max_items: int = 1000
    ) -> dict[str, Any]:
        """Lit les métadonnées et tous les morceaux d'une playlist Spotify (compatible 2026 /items et /tracks)."""
        async with httpx.AsyncClient(timeout=20.0) as client:
            meta_resp = await self._api_request(
                "GET", f"/playlists/{playlist_id}", client=client
            )
            if meta_resp.status_code == 403:
                raise SpotifyServiceError(
                    "Accès refusé à cette playlist Spotify (403). Reconnectez Spotify pour autoriser la lecture des playlists privées.",
                    status_code=403,
                    code="spotify_missing_read_scope",
                )
            if meta_resp.status_code != 200:
                detail = _extract_spotify_error(meta_resp)
                raise SpotifyServiceError(
                    f"Impossible de charger la playlist Spotify ({meta_resp.status_code}) : {detail}",
                    status_code=meta_resp.status_code,
                    code="spotify_fetch_playlist_failed",
                )

            pl_data = meta_resp.json()
            images = pl_data.get("images") or []
            playlist_meta = {
                "id": pl_data.get("id", playlist_id),
                "name": pl_data.get("name") or "Playlist Spotify",
                "description": pl_data.get("description") or "",
                "spotify_url": (pl_data.get("external_urls") or {}).get(
                    "spotify", f"https://open.spotify.com/playlist/{playlist_id}"
                ),
                "image_url": images[0]["url"] if images else "",
            }

            tracks: list[dict[str, Any]] = []
            seen_keys: set[tuple[str, str, str]] = set()
            offset = 0
            limit = 100
            endpoint_suffix = "items"

            while len(tracks) < max_items:
                items_resp = await self._api_request(
                    "GET",
                    f"/playlists/{playlist_id}/{endpoint_suffix}",
                    params={"limit": limit, "offset": offset},
                    client=client,
                )
                if items_resp.status_code == 404 and endpoint_suffix == "items":
                    endpoint_suffix = "tracks"
                    items_resp = await self._api_request(
                        "GET",
                        f"/playlists/{playlist_id}/{endpoint_suffix}",
                        params={"limit": limit, "offset": offset},
                        client=client,
                    )
                if items_resp.status_code != 200:
                    detail = _extract_spotify_error(items_resp)
                    raise SpotifyServiceError(
                        f"Impossible de lire les morceaux de la playlist ({items_resp.status_code}) : {detail}",
                        status_code=items_resp.status_code,
                        code="spotify_fetch_items_failed",
                    )

                page = items_resp.json()
                raw_items = page.get("items") or []

                for entry in raw_items:
                    if not isinstance(entry, dict):
                        continue
                    # Supporte à la fois le format 2026 (`item`) et le format historique (`track`)
                    media = entry.get("item") or entry.get("track")
                    if not isinstance(media, dict):
                        continue
                    if media.get("type") == "episode":
                        continue

                    title = (media.get("name") or "").strip()
                    artists = [
                        a.get("name", "").strip()
                        for a in (media.get("artists") or [])
                        if isinstance(a, dict) and a.get("name")
                    ]
                    artist = ", ".join(artists)
                    if not artist or not title:
                        continue

                    album_obj = media.get("album") or {}
                    album_name = (album_obj.get("name") or "").strip()
                    release_date = str(album_obj.get("release_date") or "")
                    year = release_date[:4] if len(release_date) >= 4 and release_date[:4].isdigit() else ""

                    dedup_key = (artist.lower(), album_name.lower(), title.lower())
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    tracks.append(
                        {
                            "artist": artist,
                            "title": title,
                            "album": album_name,
                            "genre": "",
                            "year": year,
                            "rating": "",
                            "is_favorite": False,
                            "tags": "",
                        }
                    )

                if not page.get("next") or len(raw_items) < limit:
                    break
                offset += limit

        return {"playlist": playlist_meta, "tracks": tracks[:max_items]}


def _extract_spotify_error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body.get("error"), dict):
            return str(body["error"].get("message") or resp.text[:200])
        if body.get("error_description"):
            return str(body["error_description"])
        if body.get("error"):
            return str(body["error"])
    except Exception:
        pass
    return resp.text[:200] or "Erreur inconnue"
