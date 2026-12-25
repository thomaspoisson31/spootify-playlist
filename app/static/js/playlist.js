/**
 * Studio de génération IA (Gemini + Grounding) + vue Playlist + Chat d'affinage en direct.
 */

import { api } from "./api.js";

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

function formatDuration(ms) {
  if (!ms || Number.isNaN(ms)) return "—";
  const totalSec = Math.floor(ms / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function formatTotalDuration(tracks) {
  const totalMs = tracks.reduce((acc, t) => acc + (t.duration_ms || 0), 0);
  if (!totalMs) return "";
  const totalMin = Math.round(totalMs / 60000);
  if (totalMin < 60) return `${totalMin} min`;
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return `${h} h ${String(m).padStart(2, "0")} min`;
}

export function initPlaylistModule({
  showToast,
  switchView,
  refreshHistory,
  getSpotifyConnected,
  onAuthExpired,
}) {
  // Studio elements
  const generateForm = document.getElementById("generate-form");
  const promptInput = document.getElementById("prompt-input");
  const hybridAutoBtn = document.getElementById("btn-hybrid-auto");
  const hybridCustomBtn = document.getElementById("btn-hybrid-custom");
  const sliderWrapper = document.getElementById("hybrid-slider-wrapper");
  const discoverySlider = document.getElementById("discovery-slider");
  const sliderReadout = document.getElementById("slider-readout");
  const trackCountSelect = document.getElementById("track-count-select");
  const publicToggle = document.getElementById("playlist-public-toggle");
  const publicLabel = document.getElementById("playlist-public-label");
  const generateBtn = document.getElementById("btn-generate");

  // Playlist view elements
  const coverEl = document.getElementById("playlist-cover");
  const visibilityBadge = document.getElementById("pl-visibility-badge");
  const ratioBadge = document.getElementById("pl-ratio-badge");
  const titleEl = document.getElementById("pl-title");
  const descEl = document.getElementById("pl-description");
  const statsEl = document.getElementById("pl-stats");
  const spotifyLinkEl = document.getElementById("pl-spotify-link");
  const newPlaylistBtn = document.getElementById("btn-new-playlist");

  const groundingBox = document.getElementById("pl-grounding-box");
  const groundingSummary = document.getElementById("pl-grounding-summary");
  const groundingQueries = document.getElementById("pl-grounding-queries");
  const groundingSources = document.getElementById("pl-grounding-sources");

  const notFoundBox = document.getElementById("pl-notfound-box");
  const notFoundSummary = document.getElementById("pl-notfound-summary");
  const notFoundList = document.getElementById("pl-notfound-list");

  const tracklistEl = document.getElementById("pl-tracklist");
  const tracksCountEl = document.getElementById("pl-tracks-count");

  // Chat elements
  const chatMessagesEl = document.getElementById("chat-messages");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const chatSendBtn = document.getElementById("btn-chat-send");

  let hybridMode = "auto";
  let currentPlaylist = null;

  function setButtonLoading(btn, loading, loadingLabel = null) {
    btn.disabled = loading;
    const labelSpan = btn.querySelector(".btn-label");
    if (labelSpan) {
      if (loading && loadingLabel) {
        btn.dataset.origLabel = btn.dataset.origLabel || labelSpan.textContent;
        labelSpan.textContent = loadingLabel;
      } else if (!loading && btn.dataset.origLabel) {
        labelSpan.textContent = btn.dataset.origLabel;
      }
    }
    btn.querySelector(".spinner")?.classList.toggle("hidden", !loading);
  }

  function updateHybridUI() {
    hybridAutoBtn.classList.toggle("active", hybridMode === "auto");
    hybridCustomBtn.classList.toggle("active", hybridMode === "custom");
    sliderWrapper.classList.toggle("is-auto", hybridMode === "auto");

    if (hybridMode === "auto") {
      sliderReadout.textContent = "Auto — détecté selon le prompt";
    } else {
      const disc = Number(discoverySlider.value);
      const lib = 100 - disc;
      if (disc === 0) {
        sliderReadout.textContent = "100 % Bibliothèque CSV";
      } else if (disc === 100) {
        sliderReadout.textContent = "100 % Découverte";
      } else {
        sliderReadout.textContent = `${lib} % Bibliothèque • ${disc} % Découverte`;
      }
    }
  }

  hybridAutoBtn.addEventListener("click", () => {
    hybridMode = "auto";
    updateHybridUI();
  });

  hybridCustomBtn.addEventListener("click", () => {
    hybridMode = "custom";
    updateHybridUI();
  });

  discoverySlider.addEventListener("input", () => {
    hybridMode = "custom";
    updateHybridUI();
  });

  publicToggle.addEventListener("change", () => {
    publicLabel.textContent = publicToggle.checked ? "Playlist publique" : "Playlist privée";
  });

  // Suggestions de prompts
  document.querySelectorAll(".prompt-suggestions .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      promptInput.value = chip.dataset.prompt || "";
      promptInput.focus();
    });
  });

  // Suggestions de chat
  document.querySelectorAll(".chat-suggestions .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      chatInput.value = chip.dataset.chat || "";
      chatInput.focus();
    });
  });

  newPlaylistBtn.addEventListener("click", () => {
    switchView("studio");
    promptInput.focus();
  });

  // Ctrl+Enter / Enter raccourcis
  promptInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      generateForm.requestSubmit();
    }
  });

  chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      chatForm.requestSubmit();
    }
  });

  function renderCover(tracks) {
    const images = [];
    for (const t of tracks) {
      if (t.album_image && !images.includes(t.album_image)) {
        images.push(t.album_image);
      }
      if (images.length === 4) break;
    }

    coverEl.classList.remove("single-img");
    if (images.length >= 4) {
      coverEl.innerHTML = images
        .map((src) => `<img src="${escapeHtml(src)}" alt="" loading="lazy" />`)
        .join("");
    } else if (images.length >= 1) {
      coverEl.classList.add("single-img");
      coverEl.innerHTML = `<img src="${escapeHtml(images[0])}" alt="" loading="lazy" />`;
    } else {
      coverEl.textContent = "♫";
    }
  }

  function renderPlaylist(playlist) {
    currentPlaylist = playlist;
    const tracks = playlist.tracks || [];
    const notFound = playlist.not_found || [];
    const libCount = tracks.filter((t) => t.source === "library").length;
    const discCount = tracks.length - libCount;

    renderCover(tracks);
    visibilityBadge.textContent = playlist.is_public ? "Playlist publique" : "Playlist privée";
    ratioBadge.textContent =
      playlist.hybrid_mode === "auto"
        ? "Mode Auto"
        : `${100 - playlist.discovery_ratio} % Biblio / ${playlist.discovery_ratio} % Découverte`;

    titleEl.textContent = playlist.name;
    descEl.textContent = playlist.description || "";

    const dur = formatTotalDuration(tracks);
    statsEl.textContent = [
      `${tracks.length} morceau${tracks.length > 1 ? "x" : ""}`,
      dur,
      `${libCount} Bibliothèque`,
      `${discCount} Découverte`,
    ]
      .filter(Boolean)
      .join(" • ");

    if (playlist.spotify_url) {
      spotifyLinkEl.href = playlist.spotify_url;
      spotifyLinkEl.classList.remove("hidden");
    } else {
      spotifyLinkEl.classList.add("hidden");
    }

    // Grounding sources
    const queries = playlist.grounding_queries || [];
    const sources = playlist.grounding_sources || [];
    if (queries.length || sources.length) {
      groundingBox.classList.remove("hidden");
      groundingSummary.textContent = `Recherche web Gemini : ${queries.length} requête(s), ${sources.length} source(s)`;
      groundingQueries.innerHTML = queries
        .map((q) => `<span class="meta-pill">🔍 ${escapeHtml(q)}</span>`)
        .join("");
      groundingSources.innerHTML = sources
        .slice(0, 10)
        .map(
          (s) =>
            `<a class="source-link" href="${escapeHtml(s.url)}" target="_blank" rel="noopener noreferrer">↗ ${escapeHtml(s.title)}</a>`
        )
        .join("");
    } else {
      groundingBox.classList.add("hidden");
    }

    // Morceaux introuvables
    if (notFound.length) {
      notFoundBox.classList.remove("hidden");
      notFoundSummary.textContent = `⚠ ${notFound.length} morceau(x) suggéré(s) par l'IA introuvable(s) sur Spotify`;
      notFoundList.innerHTML = notFound
        .map(
          (t) =>
            `<li><strong>${escapeHtml(t.artist)}</strong> — ${escapeHtml(t.title)}${t.reason ? ` <em>(${escapeHtml(t.reason)})</em>` : ""}</li>`
        )
        .join("");
    } else {
      notFoundBox.classList.add("hidden");
    }

    // Tracklist
    tracksCountEl.textContent = `${tracks.length} titre${tracks.length > 1 ? "s" : ""}`;
    tracklistEl.innerHTML = tracks
      .map((t, idx) => {
        const displayTitle = t.spotify_name || t.title;
        const displayArtist = t.spotify_artist || t.artist;
        const thumb = t.album_image
          ? `<img src="${escapeHtml(t.album_image)}" alt="" loading="lazy" />`
          : "♫";
        const sourceClass = t.source === "library" ? "source-library" : "source-discovery";
        const sourceLabel = t.source === "library" ? "Bibliothèque" : "Découverte";

        return `
          <div class="track-row" data-index="${idx}">
            <span class="track-index">${idx + 1}</span>
            <div class="track-thumb">${thumb}</div>
            <div class="track-info">
              <div class="track-title">${escapeHtml(displayTitle)}</div>
              <div class="track-artist">${escapeHtml(displayArtist)}${t.album_name ? ` • ${escapeHtml(t.album_name)}` : ""}</div>
              ${t.reason ? `<div class="track-reason">${escapeHtml(t.reason)}</div>` : ""}
            </div>
            <span class="source-pill ${sourceClass}">${sourceLabel}</span>
            <span class="track-duration">${formatDuration(t.duration_ms)}</span>
            <div class="track-actions">
              ${
                t.spotify_url
                  ? `<a class="icon-btn" href="${escapeHtml(t.spotify_url)}" target="_blank" rel="noopener noreferrer" title="Écouter sur Spotify" aria-label="Écouter ${escapeHtml(displayTitle)} sur Spotify">↗</a>`
                  : ""
              }
              <button class="icon-btn btn-remove-track" type="button" data-index="${idx}" title="Retirer de la playlist Spotify" aria-label="Retirer ${escapeHtml(displayTitle)}">✕</button>
            </div>
          </div>
        `;
      })
      .join("");

    // Suppression manuelle d'un titre
    tracklistEl.querySelectorAll(".btn-remove-track").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const index = Number(btn.dataset.index);
        if (!currentPlaylist) return;
        btn.disabled = true;
        try {
          const updated = await api.removeTrack(currentPlaylist.id, index);
          renderPlaylist(updated);
          await refreshHistory(updated.id);
          showToast("Morceau retiré de la playlist Spotify.");
        } catch (err) {
          handleApiError(err);
          btn.disabled = false;
        }
      });
    });

    renderChatMessages(playlist.messages || []);
  }

  function renderChatMessages(messages) {
    chatMessagesEl.innerHTML = messages
      .map((m) => {
        const cls = m.role === "user" ? "chat-user" : "chat-assistant";
        let diffHtml = "";
        if (m.diff) {
          const pills = [];
          if (m.diff.added_count > 0) {
            pills.push(`<span class="diff-pill diff-added">+${m.diff.added_count} ajouté(s)</span>`);
          }
          if (m.diff.removed_count > 0) {
            pills.push(`<span class="diff-pill diff-removed">-${m.diff.removed_count} retiré(s)</span>`);
          }
          if (m.diff.not_found_count > 0) {
            pills.push(`<span class="diff-pill diff-neutral">${m.diff.not_found_count} introuvable(s)</span>`);
          }
          if (pills.length) {
            diffHtml = `<div class="diff-pills">${pills.join("")}</div>`;
          }
        }
        return `<div class="chat-bubble ${cls}">${escapeHtml(m.content)}${diffHtml}</div>`;
      })
      .join("");

    chatMessagesEl.scrollTop = chatMessagesEl.scrollHeight;
  }

  function handleApiError(err) {
    if (err.code === "spotify_reauth_required" || err.code === "spotify_not_connected") {
      if (onAuthExpired) onAuthExpired();
    }
    showToast(err.message, "error");
  }

  // Soumission génération initiale
  generateForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const prompt = promptInput.value.trim();
    if (!prompt) return;

    if (!getSpotifyConnected()) {
      showToast(
        "Connectez d'abord votre compte Spotify (en haut à gauche) pour créer la playlist automatiquement.",
        "warning"
      );
      return;
    }

    setButtonLoading(generateBtn, true, "Recherche Gemini & création Spotify...");
    try {
      const playlist = await api.generatePlaylist({
        prompt,
        hybrid_mode: hybridMode,
        discovery_ratio: Number(discoverySlider.value),
        track_count: Number(trackCountSelect.value),
        is_public: publicToggle.checked,
      });

      renderPlaylist(playlist);
      switchView("playlist");
      await refreshHistory(playlist.id);
      showToast(`Playlist « ${playlist.name} » créée sur Spotify !`);
    } catch (err) {
      handleApiError(err);
    } finally {
      setButtonLoading(generateBtn, false);
    }
  });

  // Soumission affinage conversationnel
  chatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!currentPlaylist) return;
    const message = chatInput.value.trim();
    if (!message) return;

    const modeInput = chatForm.querySelector('input[name="refine-mode"]:checked');
    const mode = modeInput ? modeInput.value : "update";

    // Affiche immédiatement le message utilisateur dans le fil
    const optimisticBubble = document.createElement("div");
    optimisticBubble.className = "chat-bubble chat-user";
    optimisticBubble.textContent = message;
    chatMessagesEl.appendChild(optimisticBubble);
    chatMessagesEl.scrollTop = chatMessagesEl.scrollHeight;

    chatInput.value = "";
    setButtonLoading(chatSendBtn, true, "...");

    try {
      const updated = await api.refinePlaylist(currentPlaylist.id, {
        message,
        mode,
      });
      renderPlaylist(updated);
      await refreshHistory(updated.id);
      showToast(
        mode === "new_version"
          ? `Nouvelle playlist « ${updated.name} » créée sur Spotify !`
          : "Playlist Spotify mise à jour !"
      );
    } catch (err) {
      optimisticBubble.remove();
      chatInput.value = message;
      handleApiError(err);
    } finally {
      setButtonLoading(chatSendBtn, false);
    }
  });

  async function openPlaylistById(id) {
    try {
      const playlist = await api.getPlaylist(id);
      renderPlaylist(playlist);
      switchView("playlist");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  updateHybridUI();

  return {
    openPlaylistById,
    getCurrentPlaylistId: () => (currentPlaylist ? currentPlaylist.id : null),
  };
}
