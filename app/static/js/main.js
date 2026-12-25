/**
 * Orchestrateur principal : navigation, statut Spotify OAuth, historique et notifications.
 */

import { api } from "./api.js";
import { initLibraryModule } from "./library.js";
import { initPlaylistModule } from "./playlist.js";

const state = {
  spotifyConnected: false,
  authStatus: null,
  activeView: "studio",
  activePlaylistId: null,
};

const toastContainer = document.getElementById("toast-container");
const sidebar = document.getElementById("sidebar");

export function showToast(message, type = "success") {
  const el = document.createElement("div");
  el.className = `toast ${type === "error" ? "toast-error" : type === "warning" ? "toast-warning" : ""}`;
  el.textContent = message;
  toastContainer.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s";
    setTimeout(() => el.remove(), 260);
  }, 5000);
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${viewName}`);
  });
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  sidebar.classList.remove("open");
}

function renderSpotifyAccount(status) {
  state.authStatus = status;
  state.spotifyConnected = Boolean(status.connected);
  const disconnectedView = document.getElementById("spotify-disconnected-view");
  const connectedView = document.getElementById("spotify-connected-view");
  const loginBtn = document.getElementById("btn-spotify-login");

  disconnectedView.classList.toggle("hidden", state.spotifyConnected);
  connectedView.classList.toggle("hidden", !state.spotifyConnected);

  if (!status.configured) {
    loginBtn.classList.add("disabled");
    loginBtn.setAttribute("aria-disabled", "true");
    loginBtn.textContent = "Configurer .env Spotify";
  } else {
    loginBtn.classList.remove("disabled");
    loginBtn.removeAttribute("aria-disabled");
    loginBtn.textContent = "Connecter Spotify";
  }

  if (state.spotifyConnected && status.user) {
    const name = status.user.display_name || status.user.id || "Spotify";
    document.getElementById("spotify-user-name").textContent = name;
    const avatarEl = document.getElementById("spotify-avatar");
    if (status.user.avatar_url) {
      avatarEl.innerHTML = `<img src="${escapeHtml(status.user.avatar_url)}" alt="" />`;
    } else {
      avatarEl.textContent = name.slice(0, 2).toUpperCase();
    }
  }
}

async function refreshConfigAndAuth() {
  try {
    const [cfg, auth] = await Promise.all([api.getConfigStatus(), api.getAuthStatus()]);
    renderSpotifyAccount(auth);

    const banner = document.getElementById("setup-banner");
    const bannerText = document.getElementById("setup-banner-text");
    const missing = [];
    if (!cfg.gemini_configured) {
      missing.push("<code>GEMINI_API_KEY</code>");
    }
    if (!cfg.spotify_configured) {
      missing.push("<code>SPOTIFY_CLIENT_ID</code> / <code>SPOTIFY_CLIENT_SECRET</code>");
    }

    if (missing.length) {
      banner.classList.remove("hidden");
      bannerText.innerHTML = `Configuration requise dans votre fichier <code>.env</code> : ${missing.join(" et ")}. Copiez <code>.env.example</code> vers <code>.env</code>, renseignez vos clés (Redirect URI : <code>${escapeHtml(cfg.spotify_redirect_uri)}</code>) puis redémarrez le serveur.`;
    } else {
      banner.classList.add("hidden");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function refreshHistory(selectedId = null) {
  if (selectedId !== null) {
    state.activePlaylistId = selectedId;
  }
  const container = document.getElementById("playlist-history-list");
  const countEl = document.getElementById("sidebar-playlists-count");

  try {
    const items = await api.listPlaylists();
    countEl.textContent = String(items.length);

    if (!items.length) {
      container.innerHTML = '<div class="empty-history">Aucune playlist générée pour le moment.</div>';
      return;
    }

    container.innerHTML = items
      .map(
        (p) => `
        <div class="history-item ${p.id === state.activePlaylistId && state.activeView === "playlist" ? "active" : ""}" data-id="${p.id}" role="listitem" tabindex="0">
          <div class="history-item-body">
            <div class="history-item-title">${escapeHtml(p.name)}</div>
            <div class="history-item-meta">${p.matched_count} titres • ${p.is_public ? "Publique" : "Privée"}</div>
          </div>
          <button type="button" class="history-delete-btn" data-delete-id="${p.id}" title="Retirer de l'historique local" aria-label="Supprimer de l'historique">✕</button>
        </div>
      `
      )
      .join("");

    container.querySelectorAll(".history-item").forEach((el) => {
      const id = Number(el.dataset.id);
      el.addEventListener("click", (e) => {
        if (e.target.closest(".history-delete-btn")) return;
        state.activePlaylistId = id;
        playlistModule.openPlaylistById(id).then(() => refreshHistory(id));
      });
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          state.activePlaylistId = id;
          playlistModule.openPlaylistById(id).then(() => refreshHistory(id));
        }
      });
    });

    container.querySelectorAll(".history-delete-btn").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const id = Number(btn.dataset.deleteId);
        try {
          await api.deletePlaylistHistory(id);
          if (state.activePlaylistId === id) {
            state.activePlaylistId = null;
            switchView("studio");
          }
          await refreshHistory();
          showToast("Playlist retirée de l'historique local.", "warning");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  } catch (err) {
    showToast(err.message, "error");
  }
}

// Initialisation des modules
const libraryModule = initLibraryModule({
  showToast,
  switchView,
  onLibraryChanged: () => {},
  getAuthStatus: () => state.authStatus,
});

const playlistModule = initPlaylistModule({
  showToast,
  switchView,
  refreshHistory,
  getSpotifyConnected: () => state.spotifyConnected,
  onAuthExpired: () => refreshConfigAndAuth(),
});

// Navigation sidebar
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchView(btn.dataset.view);
    refreshHistory();
  });
});

document.getElementById("brand-home").addEventListener("click", (e) => {
  e.preventDefault();
  switchView("studio");
});

document.getElementById("btn-open-sidebar").addEventListener("click", () => {
  sidebar.classList.add("open");
});

document.getElementById("btn-close-sidebar").addEventListener("click", () => {
  sidebar.classList.remove("open");
});

document.getElementById("btn-spotify-login").addEventListener("click", (e) => {
  if (e.currentTarget.getAttribute("aria-disabled") === "true") {
    e.preventDefault();
    showToast(
      "Renseignez SPOTIFY_CLIENT_ID et SPOTIFY_CLIENT_SECRET dans votre fichier .env puis redémarrez le serveur.",
      "warning"
    );
  }
});

document.getElementById("btn-spotify-logout").addEventListener("click", async () => {
  try {
    const status = await api.logoutSpotify();
    renderSpotifyAccount(status);
    showToast("Déconnecté de Spotify.", "warning");
  } catch (err) {
    showToast(err.message, "error");
  }
});

// Lecture des paramètres de retour OAuth (?spotify=connected ou ?spotify_error=...)
function handleOAuthRedirectParams() {
  const params = new URLSearchParams(window.location.search);
  if (params.get("spotify") === "connected") {
    showToast("Compte Spotify connecté avec succès !");
    window.history.replaceState({}, "", "/");
  } else if (params.get("spotify_error")) {
    showToast(params.get("spotify_error"), "error");
    window.history.replaceState({}, "", "/");
  }
}

// Démarrage
handleOAuthRedirectParams();
await Promise.all([
  refreshConfigAndAuth(),
  libraryModule.refreshLibrary(""),
  refreshHistory(),
]);
