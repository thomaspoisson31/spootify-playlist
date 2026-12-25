/**
 * Client HTTP léger avec gestion propre des erreurs métier (CSV, Gemini, Spotify).
 */

export class ApiError extends Error {
  constructor(message, status = 500, code = "unknown_error") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request(url, options = {}) {
  const res = await fetch(url, options);
  const contentType = res.headers.get("content-type") || "";
  const isJson = contentType.includes("application/json");
  const data = isJson ? await res.json().catch(() => null) : null;

  if (!res.ok) {
    const message =
      (data && (data.detail || data.message)) ||
      `Erreur HTTP ${res.status}`;
    const code = (data && data.code) || "http_error";
    throw new ApiError(message, res.status, code);
  }
  return data;
}

export const api = {
  getConfigStatus() {
    return request("/api/config/status");
  },

  getAuthStatus() {
    return request("/auth/status");
  },

  logoutSpotify() {
    return request("/auth/logout", { method: "POST" });
  },

  getLibrary(query = "", limit = 100, offset = 0, listId = null) {
    const params = new URLSearchParams({
      q: query,
      limit: String(limit),
      offset: String(offset),
    });
    if (listId !== null && listId !== undefined) {
      params.set("list_id", String(listId));
    }
    return request(`/api/library?${params.toString()}`);
  },

  previewCsv(file) {
    const fd = new FormData();
    fd.append("file", file);
    return request("/api/library/preview", { method: "POST", body: fd });
  },

  importCsv(file, mapping, name = "") {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("mapping", JSON.stringify(mapping));
    if (name && name.trim()) {
      fd.append("name", name.trim());
    }
    return request("/api/library/import", { method: "POST", body: fd });
  },

  getSpotifyUserPlaylists() {
    return request("/api/library/spotify-playlists");
  },

  importSpotifyPlaylist(spotifyPlaylistId, name = null) {
    return request("/api/library/import-spotify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ spotify_playlist_id: spotifyPlaylistId, name }),
    });
  },

  syncSpotifyList(listId) {
    return request(`/api/library/lists/${listId}/sync`, { method: "POST" });
  },

  updateLibraryList(listId, payload, selectedListId = null) {
    const query =
      selectedListId !== null && selectedListId !== undefined
        ? `?selected_list_id=${selectedListId}`
        : "";
    return request(`/api/library/lists/${listId}${query}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  },

  deleteLibraryList(listId) {
    return request(`/api/library/lists/${listId}`, { method: "DELETE" });
  },

  clearLibrary() {
    return request("/api/library", { method: "DELETE" });
  },

  listPlaylists() {
    return request("/api/playlists");
  },

  getPlaylist(id) {
    return request(`/api/playlists/${id}`);
  },

  generatePlaylist(payload) {
    return request("/api/playlists/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  },

  refinePlaylist(id, payload) {
    return request(`/api/playlists/${id}/refine`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  },

  removeTrack(playlistId, trackIndex) {
    return request(`/api/playlists/${playlistId}/tracks/${trackIndex}`, {
      method: "DELETE",
    });
  },

  deletePlaylistHistory(id) {
    return request(`/api/playlists/${id}`, { method: "DELETE" });
  },
};
