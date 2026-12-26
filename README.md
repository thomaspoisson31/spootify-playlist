# Spootify AI — Générateur de Playlists Spotify via CSV + Gemini Grounding

Application web locale permettant de générer et de créer automatiquement des playlists personnalisées sur **Spotify** à partir :
1. De votre **bibliothèque musicale CSV** (import flexible avec aperçu, mapping de colonnes et sauvegarde locale SQLite).
2. D'un **prompt en langage naturel** interprété par **Google Gemini** (`google-genai`) avec **Google Search Grounding** (recherche web en temps réel) impérativement activé.
3. D'une **interface conversationnelle (chat)** pour affiner la playlist créée directement sur Spotify (ajouts, suppressions, remplacements) ou en générer une nouvelle version.

---

## Stack technique

- **Backend** : Python 3.12+ • **FastAPI** + **Uvicorn** • **SQLite** (persistance locale de la bibliothèque CSV, des tokens OAuth Spotify et de l'historique des playlists/chats).
- **IA** : SDK officiel **`google-genai`** (`gemini-2.5-flash` par défaut) avec outil **`GoogleSearch` Grounding** activé sur la génération et l'affinage.
- **Spotify** : API Web Spotify via **OAuth 2.0 (Authorization Code Flow)** avec `httpx`, rafraîchissement automatique du token et gestion des quotas (429 `Retry-After`).
- **Frontend** : HTML5 / CSS3 / ES Modules natifs (zéro étape de build), interface **dark mode** moderne inspirée de Spotify.

---

## Fonctionnalités principales

- **Gestion multi-listes (CSV & Playlists Spotify)** :
  - Téléchargement d'un modèle CSV délimité par tabulation (`TAB`) prêt pour Excel (`Artiste / Groupe`, `Titre Album`, puis colonnes optionnelles : `Favori`, `Année de sortie initiale`, `Genre (Lvl 1)`, `Genre (Lvl 2)`).
  - Importez **plusieurs listes d'albums CSV** et/ou **des playlists de votre profil Spotify** (`playlist-read-private`, `playlist-read-collaborative`).
  - **Cases à cocher** pour activer ou désactiver chaque liste à la volée dans le contexte envoyé à Gemini (dans l'onglet *Mes listes* comme directement dans le *Studio*).
  - Détection automatique de l'encodage (UTF-8, BOM, Windows-1252, Latin-1) et du séparateur (`TAB`, `,`, `;`, `|`), avec mapping interactif des colonnes.
  - Sauvegarde locale persistante dans `data/spootify.db` + résumé intelligent des artistes favoris/styles pour les grosses bibliothèques.
  - **Synchronisation multi-appareils par profil Spotify** : vos listes CSV, vos playlists de référence et votre historique de générations/chats sont rattachés à votre `user_id` Spotify via un cookie de session signé (`HttpOnly`, `SameSite=Lax`). Connectez-vous avec le même compte Spotify depuis un autre appareil pour retrouver instantanément tout votre profil (sur Render, ajoutez un *Persistent Disk* avec `SPOOTIFY_DB_PATH=/var/data/spootify.db` pour conserver ces données entre les redéploiements).
- **Moteur IA Gemini + Google Search Grounding** :
  - Recherche web en temps réel activée pour les requêtes d'actualité (*« dernières sorties de mes artistes préférés »*, *« albums acclamés par la critique »*, etc.), avec affichage des requêtes et sources web consultées.
  - **Mode hybride** : détection automatique selon le prompt **ou** curseur manuel `100 % Bibliothèque ↔ Mix ↔ 100 % Découverte`.
- **Création directe sur Spotify en un clic** :
  - Authentification OAuth 2.0 avec scopes `playlist-modify-private` et `playlist-modify-public`.
  - Résolution automatique des URIs Spotify, création de la playlist (privée ou publique) et ajout immédiat des morceaux.
  - Lien direct vers la playlist Spotify + affichage transparent des éventuels morceaux introuvables.
- **Chat d'affinage en direct** :
  - Discutez avec l'IA pour retirer, ajouter ou remplacer des titres (*« Enlève les morceaux trop lents »*, *« Remplace le titre X par un morceau plus récent »*, *« Ajoute 5 titres similaires »*).
  - Choix entre **modifier la playlist Spotify existante** en place ou **créer une nouvelle version**.

---

## Prérequis

- **Python 3.10+** (testé avec Python 3.12).
- Une **clé API Google Gemini** (gratuite ou payante sur [Google AI Studio](https://aistudio.google.com/apikey)).
- Un **compte Spotify** (note : depuis les mises à jour Spotify Developer 2026, la création d'une app en mode Development nécessite un compte Spotify Premium) avec une application créée sur le [Spotify Developer Dashboard](https://developer.spotify.com/dashboard).

---

## Installation & Configuration

### 1. Cloner / ouvrir le projet et créer l'environnement virtuel

Sous **Windows (PowerShell)** :

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Sous **macOS / Linux** :

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configurer les clés API (`.env`)

Copiez `.env.example` vers `.env` :

```powershell
Copy-Item .env.example .env
```

Ouvrez `.env` et renseignez vos clés :

```env
GEMINI_API_KEY=votre_cle_api_gemini
GEMINI_MODEL=gemini-2.5-flash

SPOTIFY_CLIENT_ID=votre_spotify_client_id
SPOTIFY_CLIENT_SECRET=votre_spotify_client_secret
SPOTIFY_REDIRECT_URI=http://127.0.0.1:8000/auth/callback

APP_HOST=127.0.0.1
APP_PORT=8000
```

#### Configuration Spotify for Developers (étape clé)

1. Rendez-vous sur [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) et cliquez sur **Create app**.
2. Cochez **Web API**.
3. Dans **Redirect URIs**, ajoutez exactement :
   ```
   http://127.0.0.1:8000/auth/callback
   ```
   > **Important** : Spotify impose l'adresse IP loopback `127.0.0.1` et refuse `localhost`. Accédez toujours à l'application via `http://127.0.0.1:8000` (et non `http://localhost:8000`) pour que le flux OAuth fonctionne sans erreur.
4. Enregistrez, puis copiez votre **Client ID** et **Client Secret** dans `.env`.

#### Configuration Google Gemini

1. Rendez-vous sur [aistudio.google.com/apikey](https://aistudio.google.com/apikey) et créez une clé API.
2. Copiez-la dans `GEMINI_API_KEY` dans votre `.env`.

---

## Lancement en local

```powershell
python run.py
```

Puis ouvrez votre navigateur sur : **[http://127.0.0.1:8000](http://127.0.0.1:8000)**

### Démarrage rapide en 3 étapes dans l'interface

1. Cliquez sur **Connecter Spotify** (en haut à gauche) et autorisez l'application.
2. Ouvrez l'onglet **Bibliothèque CSV**, téléchargez le modèle exemple (ou importez votre propre `.csv`), vérifiez le mapping des colonnes et cliquez sur **Importer et sauvegarder**.
3. Revenez dans **Créer une playlist**, saisissez votre prompt, ajustez si souhaité le curseur `Bibliothèque ↔ Découverte` et la visibilité `Privée / Publique`, puis cliquez sur **Générer et créer sur Spotify** !

---

## Lancer les tests automatisés

```powershell
pytest -v
```

---

## Dépannage

| Problème | Cause probable & Solution |
| --- | --- |
| `INVALID_CLIENT: Invalid redirect URI` sur Spotify | Vérifiez que `http://127.0.0.1:8000/auth/callback` est enregistré à l'identique dans le Spotify Developer Dashboard et dans `.env`. |
| Erreur `403 Forbidden` lors de la création de playlist | En mode Development, Spotify exige que votre compte utilisateur soit autorisé dans **User Management** du Dashboard (et dispose d'un abonnement Spotify Premium). |
| Erreur `429` Gemini ou Spotify | Limite de requêtes/quota temporairement atteinte. L'application gère automatiquement les petits délais Spotify (`Retry-After`) et affiche un message clair si le quota est épuisé. |
| Encodage cassé sur un CSV exporté d'Excel | Le parser détecte automatiquement UTF-8, UTF-8-BOM et Windows-1252 (`cp1252`), ainsi que le séparateur `;` utilisé par Excel en français. |
