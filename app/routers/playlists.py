"""Routes de génération, création directe sur Spotify et affinage conversationnel des playlists."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.models import (
    GeneratePlaylistRequest,
    PlaylistDetail,
    PlaylistSummary,
    RefinePlaylistRequest,
)
from app.services.gemini_service import GeminiService
from app.services.spotify_service import (
    SpotifyService,
    SpotifyServiceError,
    _normalize_match_text,
)
from app.session import get_request_user_id

router = APIRouter(prefix="/api/playlists", tags=["Playlists"])


def _effective_user_id(request: Request) -> str:
    return get_request_user_id(request) or ""


def _compute_track_diff(
    previous_tracks: list[dict[str, Any]],
    new_tracks: list[dict[str, Any]],
) -> dict[str, Any]:
    prev_by_uri = {
        t["spotify_uri"]: t for t in previous_tracks if t.get("spotify_uri")
    }
    new_by_uri = {
        t["spotify_uri"]: t for t in new_tracks if t.get("spotify_uri")
    }

    added = [
        f"{t.get('spotify_artist') or t['artist']} — {t.get('spotify_name') or t['title']}"
        for uri, t in new_by_uri.items()
        if uri not in prev_by_uri
    ]
    removed = [
        f"{t.get('spotify_artist') or t['artist']} — {t.get('spotify_name') or t['title']}"
        for uri, t in prev_by_uri.items()
        if uri not in new_by_uri
    ]
    kept_count = sum(1 for uri in new_by_uri if uri in prev_by_uri)

    return {
        "added": added,
        "removed": removed,
        "added_count": len(added),
        "removed_count": len(removed),
        "kept_count": kept_count,
    }


def _build_existing_track_cache(
    tracks: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    for t in tracks:
        if not t.get("found") or not t.get("spotify_uri"):
            continue
        k1 = (_normalize_match_text(t.get("artist", "")), _normalize_match_text(t.get("title", "")))
        cache[k1] = t
        if t.get("spotify_artist") and t.get("spotify_name"):
            k2 = (
                _normalize_match_text(t["spotify_artist"]),
                _normalize_match_text(t["spotify_name"]),
            )
            cache[k2] = t
    return cache


@router.get("", response_model=list[PlaylistSummary])
async def list_playlists(request: Request) -> list[dict[str, Any]]:
    uid = _effective_user_id(request)
    return request.app.state.db.list_playlists(user_id=uid)


@router.get("/{playlist_id}", response_model=PlaylistDetail)
async def get_playlist(playlist_id: int, request: Request) -> dict[str, Any]:
    uid = _effective_user_id(request)
    playlist = request.app.state.db.get_playlist(playlist_id, user_id=uid)
    if not playlist:
        raise HTTPException(status_code=404, detail="Playlist introuvable.")
    return playlist


@router.post("/generate", response_model=PlaylistDetail)
async def generate_playlist(
    payload: GeneratePlaylistRequest,
    request: Request,
) -> dict[str, Any]:
    db = request.app.state.db
    uid = _effective_user_id(request)
    spotify = SpotifyService(db, user_id=uid or "__anonymous__")
    gemini = GeminiService()

    # Vérifie que Spotify est connecté et rafraîchit le token si nécessaire avant de consommer Gemini
    await spotify.get_valid_access_token()

    library_tracks = db.get_enabled_library_tracks(user_id=uid)

    # 1) Appel Gemini + Google Search Grounding (dans un thread pour ne pas bloquer l'event loop)
    ai_result = await asyncio.to_thread(
        gemini.generate_playlist,
        prompt=payload.prompt,
        library_tracks=library_tracks,
        hybrid_mode=payload.hybrid_mode,
        discovery_ratio=payload.discovery_ratio,
        track_count=payload.track_count,
    )

    # 2) Résolution automatique des URIs Spotify
    matched, not_found = await spotify.resolve_tracks(ai_result["tracks"])

    if not matched:
        raise SpotifyServiceError(
            "Aucun des morceaux suggérés par Gemini n'a été trouvé sur Spotify. "
            "Essayez un prompt légèrement différent.",
            status_code=404,
            code="spotify_no_tracks_found",
        )

    # 3) Création directe de la playlist et ajout immédiat des morceaux sur Spotify
    uris = [t["spotify_uri"] for t in matched if t.get("spotify_uri")]
    created = await spotify.create_playlist_with_tracks(
        name=ai_result["playlist_name"],
        description=ai_result["description"],
        is_public=payload.is_public,
        uris=uris,
    )

    # 4) Persistance locale + ouverture de l'historique conversationnel
    record_id = db.create_playlist_record(
        spotify_playlist_id=created["id"],
        spotify_url=created["url"],
        name=ai_result["playlist_name"],
        description=ai_result["description"],
        is_public=payload.is_public,
        prompt=payload.prompt,
        hybrid_mode=payload.hybrid_mode,
        discovery_ratio=payload.discovery_ratio,
        tracks=matched,
        not_found=not_found,
        grounding_queries=ai_result["grounding_queries"],
        grounding_sources=ai_result["grounding_sources"],
        user_id=uid,
    )

    db.add_chat_message(record_id, "user", payload.prompt)
    summary_suffix = (
        f" ({len(matched)} titres ajoutés sur Spotify"
        + (f", {len(not_found)} introuvable(s)" if not_found else "")
        + ")."
    )
    db.add_chat_message(
        record_id,
        "assistant",
        ai_result["assistant_reply"] + summary_suffix,
        grounding_sources=ai_result["grounding_sources"],
    )

    playlist = db.get_playlist(record_id, user_id=uid)
    assert playlist is not None
    return playlist


@router.post("/{playlist_id}/refine", response_model=PlaylistDetail)
async def refine_playlist(
    playlist_id: int,
    payload: RefinePlaylistRequest,
    request: Request,
) -> dict[str, Any]:
    db = request.app.state.db
    uid = _effective_user_id(request)
    current = db.get_playlist(playlist_id, user_id=uid)
    if not current:
        raise HTTPException(status_code=404, detail="Playlist introuvable.")

    spotify = SpotifyService(db, user_id=uid or "__anonymous__")
    gemini = GeminiService()

    await spotify.get_valid_access_token()
    library_tracks = db.get_enabled_library_tracks(user_id=uid)

    # 1) Affinage conversationnel par Gemini (avec Google Search Grounding)
    ai_result = await asyncio.to_thread(
        gemini.refine_playlist,
        instruction=payload.message,
        current_playlist=current,
        library_tracks=library_tracks,
    )

    # 2) Résolution Spotify (réutilise le cache des titres inchangés)
    existing_cache = _build_existing_track_cache(current["tracks"])
    matched, not_found = await spotify.resolve_tracks(
        ai_result["tracks"], existing_cache=existing_cache
    )

    if not matched:
        raise SpotifyServiceError(
            "Aucun morceau de la playlist affinée n'a pu être retrouvé sur Spotify. "
            "La playlist d'origine n'a pas été modifiée.",
            status_code=404,
            code="spotify_no_tracks_found",
        )

    diff = _compute_track_diff(current["tracks"], matched)
    uris = [t["spotify_uri"] for t in matched if t.get("spotify_uri")]
    target_public = (
        payload.is_public if payload.is_public is not None else current["is_public"]
    )

    merged_queries = list(
        dict.fromkeys((current.get("grounding_queries") or []) + ai_result["grounding_queries"])
    )
    seen_src: set[str] = set()
    merged_sources: list[dict[str, str]] = []
    for src in (current.get("grounding_sources") or []) + ai_result["grounding_sources"]:
        url = src.get("url", "")
        if url and url not in seen_src:
            seen_src.add(url)
            merged_sources.append(src)

    # 3) Application sur Spotify : modification en place OU nouvelle version
    if payload.mode == "update" and current.get("spotify_playlist_id"):
        await spotify.sync_existing_playlist(
            playlist_id=current["spotify_playlist_id"],
            name=ai_result["playlist_name"],
            description=ai_result["description"],
            is_public=target_public,
            uris=uris,
        )
        db.update_playlist_record(
            playlist_id,
            name=ai_result["playlist_name"],
            description=ai_result["description"],
            is_public=target_public,
            tracks=matched,
            not_found=not_found,
            grounding_queries=merged_queries,
            grounding_sources=merged_sources,
        )
        db.add_chat_message(playlist_id, "user", payload.message)
        db.add_chat_message(
            playlist_id,
            "assistant",
            ai_result["assistant_reply"],
            diff={**diff, "mode": "update", "not_found_count": len(not_found)},
            grounding_sources=ai_result["grounding_sources"],
        )
        updated = db.get_playlist(playlist_id, user_id=uid)
        assert updated is not None
        return updated

    # Mode "new_version" : crée une nouvelle playlist Spotify sans toucher à l'originale
    new_name = ai_result["playlist_name"]
    if new_name.strip().lower() == current["name"].strip().lower():
        new_name = f"{new_name} (v2)"

    created = await spotify.create_playlist_with_tracks(
        name=new_name,
        description=ai_result["description"],
        is_public=target_public,
        uris=uris,
    )
    new_record_id = db.create_playlist_record(
        spotify_playlist_id=created["id"],
        spotify_url=created["url"],
        name=new_name,
        description=ai_result["description"],
        is_public=target_public,
        prompt=current["prompt"],
        hybrid_mode=current["hybrid_mode"],
        discovery_ratio=current["discovery_ratio"],
        tracks=matched,
        not_found=not_found,
        grounding_queries=merged_queries,
        grounding_sources=merged_sources,
        user_id=uid,
    )

    # Recopie l'historique précédent puis ajoute le nouvel échange
    for prev_msg in current.get("messages") or []:
        db.add_chat_message(
            new_record_id,
            prev_msg["role"],
            prev_msg["content"],
            diff=prev_msg.get("diff"),
            grounding_sources=prev_msg.get("grounding_sources"),
        )
    db.add_chat_message(new_record_id, "user", payload.message)
    db.add_chat_message(
        new_record_id,
        "assistant",
        f"Nouvelle playlist créée sur Spotify (« {new_name} »). {ai_result['assistant_reply']}",
        diff={**diff, "mode": "new_version", "not_found_count": len(not_found)},
        grounding_sources=ai_result["grounding_sources"],
    )

    new_playlist = db.get_playlist(new_record_id, user_id=uid)
    assert new_playlist is not None
    return new_playlist


@router.delete("/{playlist_id}/tracks/{track_index}", response_model=PlaylistDetail)
async def remove_single_track(
    playlist_id: int,
    track_index: int,
    request: Request,
) -> dict[str, Any]:
    """Permet de retirer manuellement un morceau en un clic et de synchroniser Spotify."""
    db = request.app.state.db
    uid = _effective_user_id(request)
    current = db.get_playlist(playlist_id, user_id=uid)
    if not current:
        raise HTTPException(status_code=404, detail="Playlist introuvable.")

    tracks = list(current["tracks"])
    if track_index < 0 or track_index >= len(tracks):
        raise HTTPException(status_code=400, detail="Index de morceau invalide.")

    removed_track = tracks.pop(track_index)
    uris = [t["spotify_uri"] for t in tracks if t.get("spotify_uri")]

    if current.get("spotify_playlist_id"):
        spotify = SpotifyService(db, user_id=uid or "__anonymous__")
        await spotify.sync_existing_playlist(
            playlist_id=current["spotify_playlist_id"],
            name=current["name"],
            description=current["description"],
            is_public=current["is_public"],
            uris=uris,
        )

    db.update_playlist_record(
        playlist_id,
        name=current["name"],
        description=current["description"],
        is_public=current["is_public"],
        tracks=tracks,
        not_found=current["not_found"],
        grounding_queries=current["grounding_queries"],
        grounding_sources=current["grounding_sources"],
    )
    removed_label = f"{removed_track.get('spotify_artist') or removed_track['artist']} — {removed_track.get('spotify_name') or removed_track['title']}"
    db.add_chat_message(
        playlist_id,
        "assistant",
        f"Morceau retiré manuellement de la playlist Spotify : {removed_label}.",
        diff={"added": [], "removed": [removed_label], "added_count": 0, "removed_count": 1, "kept_count": len(tracks), "mode": "update"},
    )

    updated = db.get_playlist(playlist_id, user_id=uid)
    assert updated is not None
    return updated


@router.delete("/{playlist_id}")
async def delete_playlist_history(playlist_id: int, request: Request) -> dict:
    uid = _effective_user_id(request)
    deleted = request.app.state.db.delete_playlist(playlist_id, user_id=uid)
    if not deleted:
        raise HTTPException(status_code=404, detail="Playlist introuvable.")
    return {"deleted": True}
