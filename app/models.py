"""Schémas Pydantic pour les requêtes et réponses API."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator


class ColumnMapping(BaseModel):
    artist: str = Field(..., min_length=1, description="Nom de la colonne Artiste / Groupe")
    album: Optional[str] = Field(default=None, description="Nom de la colonne Titre Album")
    rating: Optional[str] = Field(default=None, description="Nom de la colonne Favori (optionnel)")
    year: Optional[str] = Field(default=None, description="Nom de la colonne Année de sortie initiale (optionnel)")
    genre: Optional[str] = Field(default=None, description="Nom de la colonne Genre (Lvl 1) (optionnel)")
    genre_lvl2: Optional[str] = Field(default=None, description="Nom de la colonne Genre (Lvl 2) (optionnel)")
    title: Optional[str] = Field(default=None, description="Nom de la colonne Titre de morceau (optionnel)")
    tags: Optional[str] = None

    @model_validator(mode="after")
    def validate_album_or_title(self) -> "ColumnMapping":
        if not (self.album and self.album.strip()) and not (self.title and self.title.strip()):
            raise ValueError(
                "Sélectionnez au moins « Titre Album » (ou une colonne « Titre » de morceau)."
            )
        return self


class CsvPreviewResponse(BaseModel):
    filename: str
    encoding: str
    delimiter: str
    headers: list[str]
    suggested_mapping: dict[str, Optional[str]]
    preview_rows: list[dict[str, str]]
    total_rows: int


class LibraryTrack(BaseModel):
    id: Optional[int] = None
    list_id: Optional[int] = None
    list_name: str = ""
    list_source_type: str = "csv"
    artist: str
    title: str = ""
    album: str = ""
    genre: str = ""
    genre_lvl2: str = ""
    year: str = ""
    rating: str = ""
    is_favorite: bool = False
    tags: str = ""


class LibraryListInfo(BaseModel):
    id: int
    name: str
    source_type: Literal["csv", "spotify_playlist"]
    source_ref: str = ""
    spotify_url: str = ""
    image_url: str = ""
    enabled: bool = True
    item_count: int = 0
    unique_artists: int = 0
    favorites_count: int = 0
    is_album_list: bool = True
    created_at: str
    updated_at: str


class UpdateLibraryListRequest(BaseModel):
    enabled: Optional[bool] = None
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)


class ImportSpotifyPlaylistRequest(BaseModel):
    spotify_playlist_id: str = Field(..., min_length=1)
    name: Optional[str] = Field(default=None, max_length=120)


class SpotifyUserPlaylist(BaseModel):
    id: str
    name: str
    description: str = ""
    public: Optional[bool] = None
    collaborative: bool = False
    owner_name: str = ""
    track_count: int = 0
    spotify_url: str = ""
    image_url: str = ""
    already_imported: bool = False
    imported_list_id: Optional[int] = None


class LibraryStats(BaseModel):
    total_tracks: int
    unique_artists: int
    favorites_count: int
    top_artists: list[dict[str, Any]]
    top_genres: list[dict[str, Any]]
    top_tags: list[dict[str, Any]]


class LibraryResponse(BaseModel):
    has_library: bool
    filename: Optional[str] = None
    imported_at: Optional[str] = None
    mapping: Optional[dict[str, Optional[str]]] = None
    lists: list[LibraryListInfo] = Field(default_factory=list)
    active_lists_count: int = 0
    selected_list_id: Optional[int] = None
    stats: LibraryStats
    tracks: list[LibraryTrack]
    total_filtered: int


class GroundingSource(BaseModel):
    title: str
    url: str


class PlaylistTrack(BaseModel):
    artist: str
    title: str
    source: Literal["library", "discovery"] = "discovery"
    reason: str = ""
    found: bool = False
    spotify_uri: Optional[str] = None
    spotify_id: Optional[str] = None
    spotify_url: Optional[str] = None
    spotify_name: Optional[str] = None
    spotify_artist: Optional[str] = None
    album_name: Optional[str] = None
    album_image: Optional[str] = None
    duration_ms: Optional[int] = None
    preview_url: Optional[str] = None


class GeneratePlaylistRequest(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=2000)
    hybrid_mode: Literal["auto", "custom"] = "auto"
    discovery_ratio: int = Field(50, ge=0, le=100)
    track_count: int = Field(20, ge=5, le=50)
    is_public: bool = False


class RefinePlaylistRequest(BaseModel):
    message: str = Field(..., min_length=2, max_length=2000)
    mode: Literal["update", "new_version"] = "update"
    is_public: Optional[bool] = None


class ChatMessage(BaseModel):
    id: int
    playlist_id: int
    role: Literal["user", "assistant"]
    content: str
    diff: Optional[dict[str, Any]] = None
    grounding_sources: list[GroundingSource] = Field(default_factory=list)
    created_at: str


class PlaylistDetail(BaseModel):
    id: int
    spotify_playlist_id: Optional[str] = None
    spotify_url: Optional[str] = None
    name: str
    description: str
    is_public: bool
    prompt: str
    hybrid_mode: str
    discovery_ratio: int
    tracks: list[PlaylistTrack]
    not_found: list[PlaylistTrack]
    grounding_queries: list[str]
    grounding_sources: list[GroundingSource]
    created_at: str
    updated_at: str
    messages: list[ChatMessage] = Field(default_factory=list)


class PlaylistSummary(BaseModel):
    id: int
    spotify_playlist_id: Optional[str] = None
    spotify_url: Optional[str] = None
    name: str
    description: str
    is_public: bool
    matched_count: int
    not_found_count: int
    created_at: str
    updated_at: str
