"""Routes de gestion des listes musicales (multi-listes CSV & playlists Spotify, activation IA, aperçu)."""

from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile

from app.models import (
    ColumnMapping,
    CsvPreviewResponse,
    ImportSpotifyPlaylistRequest,
    LibraryResponse,
    SpotifyUserPlaylist,
    UpdateLibraryListRequest,
)
from app.services.csv_service import (
    CsvFormatError,
    apply_mapping_to_csv,
    compute_library_stats,
    generate_template_csv,
    preview_csv,
)
from app.services.spotify_service import SpotifyService
from app.session import get_request_user_id

router = APIRouter(prefix="/api/library", tags=["Bibliothèque & Listes"])


def _effective_user_id(request: Request) -> str:
    return get_request_user_id(request) or ""

MAX_CSV_SIZE_BYTES = 15 * 1024 * 1024  # 15 Mo


async def _read_upload_limited(upload: UploadFile) -> bytes:
    raw = await upload.read()
    if len(raw) > MAX_CSV_SIZE_BYTES:
        raise CsvFormatError(
            "Le fichier CSV dépasse la taille maximale autorisée (15 Mo)."
        )
    return raw


@router.get("/template")
async def download_template() -> Response:
    content = generate_template_csv()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="modele_bibliotheque_spootify.csv"'
        },
    )


@router.post("/preview", response_model=CsvPreviewResponse)
async def preview_csv_upload(file: UploadFile = File(...)) -> dict:
    filename = file.filename or "bibliotheque.csv"
    raw = await _read_upload_limited(file)
    return preview_csv(filename=filename, raw=raw, max_preview=8)


@router.post("/import", response_model=LibraryResponse)
async def import_csv_library(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(...),
    name: Optional[str] = Form(default=None),
) -> dict:
    filename = file.filename or "bibliotheque.csv"
    raw = await _read_upload_limited(file)

    try:
        mapping_dict = json.loads(mapping)
        validated_mapping = ColumnMapping.model_validate(mapping_dict).model_dump()
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                "Mapping de colonnes invalide : assurez-vous de sélectionner au moins "
                f"« Artiste / Groupe » et « Titre Album » ({exc})."
            ),
        ) from exc

    tracks = apply_mapping_to_csv(raw, validated_mapping)
    db = request.app.state.db
    uid = _effective_user_id(request)
    new_list_id = db.save_library(
        filename=filename,
        mapping=validated_mapping,
        tracks=tracks,
        name=name.strip() if name and name.strip() else None,
        user_id=uid,
    )

    return _build_library_response(
        db, query="", limit=100, offset=0, list_id=new_list_id, user_id=uid
    )


@router.get("/spotify-playlists", response_model=list[SpotifyUserPlaylist])
async def list_spotify_user_playlists(request: Request) -> list[dict]:
    """Récupère les playlists du profil Spotify connecté pour les importer comme listes de référence."""
    db = request.app.state.db
    uid = _effective_user_id(request)
    spotify = SpotifyService(db, user_id=uid or "__anonymous__")
    playlists = await spotify.list_user_playlists()

    existing_lists = db.list_library_lists(user_id=uid)
    imported_map = {
        item["source_ref"]: item["id"]
        for item in existing_lists
        if item["source_type"] == "spotify_playlist" and item["source_ref"]
    }

    for pl in playlists:
        imported_id = imported_map.get(pl["id"])
        pl["already_imported"] = imported_id is not None
        pl["imported_list_id"] = imported_id

    return playlists


@router.post("/import-spotify", response_model=LibraryResponse)
async def import_spotify_playlist(
    payload: ImportSpotifyPlaylistRequest,
    request: Request,
) -> dict:
    """Importe (ou met à jour) une playlist Spotify du profil comme liste interprétable par l'IA."""
    db = request.app.state.db
    uid = _effective_user_id(request)
    spotify = SpotifyService(db, user_id=uid or "__anonymous__")

    fetched = await spotify.fetch_playlist_items(payload.spotify_playlist_id)
    meta = fetched["playlist"]
    tracks = fetched["tracks"]

    if not tracks:
        raise HTTPException(
            status_code=400,
            detail=f"La playlist Spotify « {meta['name']} » ne contient aucun morceau musical exploitable.",
        )

    list_name = (payload.name or meta["name"] or "Playlist Spotify").strip()
    existing = db.find_spotify_list_by_playlist_id(payload.spotify_playlist_id, user_id=uid)

    if existing:
        list_id = int(existing["id"])
        db.replace_library_list_tracks(
            list_id,
            tracks,
            name=list_name,
            spotify_url=meta.get("spotify_url", ""),
            image_url=meta.get("image_url", ""),
            user_id=uid,
        )
        db.update_library_list(list_id, enabled=True, user_id=uid)
    else:
        list_id = db.create_library_list(
            name=list_name,
            source_type="spotify_playlist",
            source_ref=payload.spotify_playlist_id,
            spotify_url=meta.get("spotify_url", ""),
            image_url=meta.get("image_url", ""),
            tracks=tracks,
            enabled=True,
            user_id=uid,
        )

    return _build_library_response(
        db, query="", limit=100, offset=0, list_id=list_id, user_id=uid
    )


@router.post("/lists/{list_id}/sync", response_model=LibraryResponse)
async def sync_spotify_list(list_id: int, request: Request) -> dict:
    """Resynchronise une liste liée à une playlist Spotify."""
    db = request.app.state.db
    uid = _effective_user_id(request)
    item = db.get_library_list(list_id, user_id=uid)
    if not item:
        raise HTTPException(status_code=404, detail="Liste introuvable.")
    if item["source_type"] != "spotify_playlist" or not item["source_ref"]:
        raise HTTPException(
            status_code=400,
            detail="Seules les listes issues d'une playlist Spotify peuvent être synchronisées.",
        )

    spotify = SpotifyService(db, user_id=uid or "__anonymous__")
    fetched = await spotify.fetch_playlist_items(item["source_ref"])
    meta = fetched["playlist"]
    tracks = fetched["tracks"]

    if not tracks:
        raise HTTPException(
            status_code=400,
            detail="Aucun morceau trouvé dans cette playlist Spotify lors de la synchronisation.",
        )

    db.replace_library_list_tracks(
        list_id,
        tracks,
        spotify_url=meta.get("spotify_url", item["spotify_url"]),
        image_url=meta.get("image_url", item["image_url"]),
        user_id=uid,
    )
    return _build_library_response(
        db, query="", limit=100, offset=0, list_id=list_id, user_id=uid
    )


@router.patch("/lists/{list_id}", response_model=LibraryResponse)
async def update_library_list(
    list_id: int,
    payload: UpdateLibraryListRequest,
    request: Request,
    selected_list_id: Optional[int] = Query(default=None),
) -> dict:
    """Coche / décoche une liste pour l'IA ou la renomme."""
    db = request.app.state.db
    uid = _effective_user_id(request)
    updated = db.update_library_list(
        list_id, enabled=payload.enabled, name=payload.name, user_id=uid
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Liste introuvable.")
    return _build_library_response(
        db, query="", limit=100, offset=0, list_id=selected_list_id, user_id=uid
    )


@router.delete("/lists/{list_id}", response_model=LibraryResponse)
async def delete_library_list(list_id: int, request: Request) -> dict:
    db = request.app.state.db
    uid = _effective_user_id(request)
    if not db.delete_library_list(list_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Liste introuvable.")
    return _build_library_response(
        db, query="", limit=100, offset=0, list_id=None, user_id=uid
    )


@router.get("", response_model=LibraryResponse)
async def get_library(
    request: Request,
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    list_id: Optional[int] = Query(default=None),
) -> dict:
    db = request.app.state.db
    uid = _effective_user_id(request)
    return _build_library_response(
        db, query=q, limit=limit, offset=offset, list_id=list_id, user_id=uid
    )


@router.delete("")
async def clear_library(request: Request) -> dict:
    db = request.app.state.db
    uid = _effective_user_id(request)
    db.clear_library(user_id=uid)
    return {"cleared": True}


def _build_library_response(
    db,
    *,
    query: str,
    limit: int,
    offset: int,
    list_id: Optional[int] = None,
    user_id: Optional[str] = None,
) -> dict:
    lists = db.list_library_lists(user_id=user_id)
    active_lists = [l for l in lists if l["enabled"]]

    valid_list_id = list_id if any(l["id"] == list_id for l in lists) else None

    if valid_list_id is not None:
        all_for_stats, _ = db.search_library_tracks(
            query="", limit=100000, offset=0, list_id=valid_list_id, user_id=user_id
        )
        filtered_tracks, total_filtered = db.search_library_tracks(
            query=query, limit=limit, offset=offset, list_id=valid_list_id, user_id=user_id
        )
        selected_meta = next((l for l in lists if l["id"] == valid_list_id), None)
    else:
        all_for_stats = db.get_enabled_library_tracks(user_id=user_id)
        filtered_tracks, total_filtered = db.search_library_tracks(
            query=query,
            limit=limit,
            offset=offset,
            enabled_only=bool(active_lists),
            user_id=user_id,
        )
        selected_meta = lists[0] if lists else None

    stats = compute_library_stats(all_for_stats)

    return {
        "has_library": bool(lists),
        "filename": (selected_meta["source_ref"] or selected_meta["name"]) if selected_meta else None,
        "imported_at": selected_meta["updated_at"] if selected_meta else None,
        "mapping": None,
        "lists": lists,
        "active_lists_count": len(active_lists),
        "selected_list_id": valid_list_id,
        "stats": stats,
        "tracks": filtered_tracks,
        "total_filtered": total_filtered,
    }
