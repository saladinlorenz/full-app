# AGENT-CONTROL — Postiz-Py (scheduler réseaux sociaux 100% Python)

> Contrôle total par agent autonome (Windows, PowerShell, zéro intervention humaine).
> Doc générée le 2026-10-08.

---

## 1. Identité de l'app

| Champ | Valeur |
|---|---|
| Nom | Postiz Python — planificateur/publisher de posts réseaux sociaux, pure Python (pas de Node/Redis/Postgres) |
| Racine code | `E:\allin1-agent\apps\postiz-py` |
| Type | 1 process FastAPI + SQLite + 1 thread scheduler daemon |
| Python | 3.12.10 (venv `.venv` DÉJÀ PRÊT, deps installées — ne pas recréer) |
| Port | **8000** (uvicorn) ⚠️ port parfois occupé par une copie à `E:\postiz\postiz-py` |
| DB | SQLite `./postiz.db` (cwd-relative) |
| UI | Vanilla JS SPA sur `/` (aucun bundler) |
| Auth | JWT HS256 (`Authorization: Bearer <token>`), expiration 7 j |
| Licence | Apache-2.0 |

**Ce que ça permet à un agent :** register/login, connecter 19 plateformes, uploader des médias, créer/scheduler/publier des posts, lire l'état (QUEUE/PUBLISHED/ERROR), retry, commenter, supprimer — tout en REST.

---

## 2. État machine connu (vérifié 2026-10-08)

| Élément | État |
|---|---|
| `.venv` | **Prêt** (Python 3.12.10, fastapi 0.142.4, uvicorn 0.54, sqlalchemy 2.1.4, httpx 0.28.1, pyjwt, bcrypt, pillow, quickjs…) |
| Port 8000 | **OCCUPÉ** par instance jumelle lancée depuis `E:\postiz\postiz-py` (PIDs 2152/10472) — voir §5.2 pour libérer |
| `postiz.db` | 4 users, 4 orgs, **0 intégrations, 0 posts** → il faut register + connecter une plateforme |
| `.env` | **Absent** (defaults appliqués : `JWT_SECRET=change-me`) |
| `uploads/` | Présent, vide |
| Copie jumelle identique | `E:\postiz\postiz-py` (byte-identique) — attention aux conflits de port/DB |

---

## 3. Variables d'environnement (`.env` lu par pydantic-settings, cwd-relative)

Fichier `.env.example` complet. Toutes les var de `app/core/config.py` :

| Var | Défaut | Rôle |
|---|---|---|
| `FRONTEND_URL` / `BACKEND_URL` | http://localhost:8000 | base URLs (redirect OAuth) |
| `DATABASE_URL` | `sqlite:///./postiz.db` | SQLite (**relatif au cwd**) |
| `JWT_SECRET` | `change-me` | signature JWT |
| `JWT_ALGORITHM` / `JWT_EXPIRATION_DAYS` | HS256 / 7 | |
| `UPLOAD_DIRECTORY` | `./uploads` | stockage média |
| `SCHEDULER_INTERVAL_SECONDS` | 10 | tick du scheduler |
| `PENDING_CHECK_INTERVAL_SECONDS` / `PENDING_MAX_CHECKS` | 20 / 90 | polling uploads async |
| `REFRESH_MARGIN_SECONDS` | 300 | marge refresh OAuth |

Clés OAuth par plateforme (optionnelles, pour publier réellement) :
`LINKEDIN_CLIENT_ID/SECRET`, `MEDIUM_API_KEY` (déclaré mais non lu), `DISCORD_CLIENT_ID/SECRET/BOT_TOKEN`, `TELEGRAM_BOT_TOKEN`, `REDDIT_CLIENT_ID/SECRET`, `SLACK_CLIENT_ID/SECRET`, `MASTODON_CLIENT_ID/SECRET/URL`, `PINTEREST_CLIENT_ID/SECRET`, `YOUTUBE_CLIENT_ID/SECRET`, `FACEBOOK_APP_ID/SECRET` (sert aussi Instagram), `X_API_KEY/X_API_SECRET`, `STRIP_LINKS_FROM_X_POSTS`, `TIKTOK_CLIENT_ID/SECRET`, `THREADS_APP_ID/SECRET`, `TUMBLR_CLIENT_ID/SECRET`, `VK_ID`, `KICK_CLIENT_ID/SECRET`, `TWITCH_CLIENT_ID/SECRET`.

⚠️ **cwd obligatoire** : `.env`, `./postiz.db`, `./uploads` sont relatifs au working directory → toujours `Set-Location E:\allin1-agent\apps\postiz-py` ou `-WorkingDirectory`.

---

## 4. SETUP (idempotent, venv déjà là)

```powershell
$App = "E:\allin1-agent\apps\postiz-py"
$Py  = "$App\.venv\Scripts\python.exe"
$Base = "http://127.0.0.1:8000"
Set-Location $App
& $Py --version                          # 3.12.10
& $Py -m pip install -r "$App\requirements.txt"   # "already satisfied"
if (-not (Test-Path "$App\.env")) { Copy-Item "$App\.env.example" "$App\.env" }  # optionnel
```

---

## 5. LANCER / ARRÊTER / RESTART

### 5.1 Lancer (background, logs redirectés)

```powershell
Set-Location $App
Remove-Item "$App\server_out.txt","$App\server_err.txt" -EA SilentlyContinue
$proc = Start-Process -FilePath $Py `
  -ArgumentList @("-m","uvicorn","app.main:app","--host","127.0.0.1","--port","8000","--log-level","info") `
  -WorkingDirectory $App `
  -RedirectStandardOutput "$App\server_out.txt" `
  -RedirectStandardError  "$App\server_err.txt" `
  -WindowStyle Hidden -PassThru
$proc.Id   # retenir ce PID
```

### 5.2 Libérer le port 8000 (instance étrangère depuis E:\postiz)

```powershell
$conns = Get-NetTCPConnection -LocalPort 8000 -State Listen -EA SilentlyContinue
foreach ($c in $conns) {
  $kids = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($c.OwningProcess)" |
          Select-Object -ExpandProperty ProcessId
  foreach ($k in $kids) { Stop-Process -Id $k -Force -EA SilentlyContinue }
  Stop-Process -Id $c.OwningProcess -Force -EA SilentlyContinue
}
Start-Sleep 1
```
Alternative : binder un autre port (`--port 8010`).

### 5.3 Healthcheck (boucle)

```powershell
$ok=$false
foreach ($i in 1..30) {
  try { $r=Invoke-WebRequest "$Base/api/health" -TimeoutSec 2 -UseBasicParsing
        if ($r.StatusCode -eq 200 -and $r.Content -match 'ok') { $ok=$true; break } } catch {}
  Start-Sleep 1
}
if (-not $ok) { Get-Content "$App\server_err.txt" -Tail 30; throw "unhealthy" }
Invoke-RestMethod "$Base/api/health"   # {"status":"ok"}
```
Confirm scheduler : ligne `scheduler started (interval=10s)` dans `server_err.txt`.

### 5.4 Arrêter

```powershell
$pids = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -EA SilentlyContinue | Select-Object -ExpandProperty OwningProcess)
foreach ($p in $pids) {
  $kids = Get-CimInstance Win32_Process -Filter "ParentProcessId=$p" | Select-Object -ExpandProperty ProcessId
  foreach ($k in $kids) { Stop-Process -Id $k -Force -EA SilentlyContinue }
  Stop-Process -Id $p -Force -EA SilentlyContinue
}
```

### 5.5 Restart : §5.4 → §5.1 → §5.3.

---

## 6. Workflow agent complet (auth → provider → post)

### 6.1 Register / Login (JWT)

```powershell
$reg = Invoke-RestMethod -Method Post "$Base/auth/register" -ContentType 'application/json' `
  -Body '{"email":"agent@example.com","password":"password123","name":"Agent","organization":"AgentOrg"}'
$TOKEN = $reg.token
$H = @{ Authorization = "Bearer $TOKEN" }
# si 409 (email déjà pris) :
$login = Invoke-RestMethod -Method Post "$Base/auth/login" -ContentType 'application/json' `
  -Body '{"email":"agent@example.com","password":"password123"}'
$TOKEN = $login.token
```

### 6.2 Lister providers / intégrations

```powershell
Invoke-RestMethod "$Base/auth/me" -Headers $H
Invoke-RestMethod "$Base/integrations/providers" -Headers $H    # 19 providers
Invoke-RestMethod "$Base/integrations/list" -Headers $H         # [] tant que rien connecté
```

### 6.3 Connecter un compte — 2 modes

**A) Credentials (AUTOMATISABLE sans navigateur)** — `bluesky`, `medium`, `telegram` :
```powershell
# OAuth dance URL (optionnel) :
Invoke-RestMethod "$Base/integrations/social/x" -Headers $H            # {url,state}
# Bluesky : encoder {service,identifier,password} en base64 → champ code
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(
  '{"service":"https://bsky.social","identifier":"user.bsky.social","password":"APP-PASSWORD"}'))
Invoke-RestMethod -Method Post "$Base/integrations/social-connect/bluesky" -Headers $H `
  -ContentType 'application/json' -Body ('{"code":"' + $b64 + '","state":""}')
# Medium : {"code":"<base64 de apiKey>","state":""}
# Telegram : {"code":"<base64 de botToken>","state":""} ou poll POST /integrations/telegram/poll {word,botToken,offset}
```

**B) OAuth 2.0 / OAuth 1.0a (16 plateformes — requiert navigateur/consentement)** :
LinkedIn, Discord, Reddit, Slack, Mastodon, Pinterest, YouTube, Facebook, Instagram, Threads, Tumblr, TikTok, Twitch, VK, Kick, X.
L'agent peut seulement amorcer la danse (`GET /integrations/social/{p}` → `{url,state}`) ; la complétion nécessite un callback humain ou injection de credentials. Redirect URI : `{FRONTEND_URL}/integrations/social/{provider}`.

### 6.4 Médias

```powershell
curl.exe -s -X POST "$Base/media/upload" -H "Authorization: Bearer $TOKEN" -F "file=@C:\path\cover.png"
# types: .png .jpg .jpeg .gif .webp .mp4 .mov .webm — max 100 MB
# réponse: {id, path, type:"image"|"video", originalName}  → path utilisé dans image[].path
Invoke-RestMethod "$Base/media/list" -Headers $H      # 100 derniers
```

### 6.5 Créer un post (schedule)

```powershell
$body = @{ posts = @(
  @{ integrationId="INT_1"; content="Hello from agent"; publishDate="2026-10-10T09:00:00"; group="g1";
    image=@(@{ path="abc.png"; type="image"; alt="" }) }
)} | ConvertTo-Json -Depth 6
Invoke-RestMethod -Method Post "$Base/posts" -Headers $H -ContentType 'application/json' -Body $body
```
`PostEntry` : `integrationId` (req), `content`, `publishDate` (req ISO8601), `image[]`, `settings{}`, `group`, `delay` (minutes, pour commentaires), `draft` (bool), `parentPostId`.
États : `DRAFT → QUEUE → PUBLISHED | ERROR`. ERROR → retry via `PUT /posts/{id}/date` `{"action":"schedule"}`.

### 6.6 Lire / piloter les posts

```powershell
Invoke-RestMethod "$Base/posts" -Headers $H                          # max 500, trié par publishDate
Invoke-RestMethod "$Base/posts/group/g1" -Headers $H
Invoke-RestMethod -Method Post "$Base/posts/POST_ID/now" -Headers $H  # publish immédiat (sync)
Invoke-RestMethod -Method Put "$Base/posts/POST_ID/date" -Headers $H -ContentType 'application/json' `
  -Body '{"publishDate":"2026-10-11T10:00:00","action":"schedule"}'   # reschedule / retry ERROR
Invoke-RestMethod -Method Delete "$Base/posts/POST_ID" -Headers $H
# watcher publication :
while ($true) { Invoke-RestMethod "$Base/posts" -Headers $H | Select id,state,error | Format-Table; Start-Sleep 5 }
```

---

## 7. Routes complètes (22 + docs + SPA)

**Public (sans auth)** : `POST /auth/register`, `POST /auth/login`, `GET /media/public/{path}`, `GET /api/health`, `/docs`, `/redoc`, `/openapi.json`, static/SPA.
**Auth requise (JWT)** : tout le reste.

| Prefix | Routes |
|---|---|
| `/auth` | `GET /auth/me` |
| `/integrations` | `GET providers`, `GET list`, `GET social/{provider}?refresh&instance` → `{url,state}`, `POST social-connect/{provider}` → array, `DELETE /{id}`, `GET /{id}/channels?key`, `POST telegram/poll` |
| `/posts` | `POST`, `GET`, `GET /group/{group}`, `POST /{id}/now`, `PUT /{id}/date`, `DELETE /{id}` |
| `/media` | `POST /upload` (multipart), `GET /list`, `GET /file/{path}` (JWT), `GET /public/{path}` (publique si row exist) |

Erreurs : `{"detail":"..."}` — 400 validation, 401 auth, 404, 409 scopes/duplicate, 413 taille. Les échecs de publication ne sont PAS dans la réponse de `POST /posts` → poller `GET /posts` (`state`, `error`).

---

## 8. Les 19 providers

`linkedin, medium, discord, telegram, reddit, slack, mastodon, pinterest, youtube, facebook, instagram, x, tiktok, bluesky, threads, tumblr, vk, kick, twitch`
(fichiers dans `app/integrations/social/`, registre `PROVIDERS` dans `__init__.py`)

| Style auth | Plateformes | Automatable ? |
|---|---|---|
| Credentials / bot token | bluesky, medium, telegram | ✅ oui (base64 dans `code`) |
| OAuth2 (+PKCE: kick, vk) | linkedin, discord, reddit, slack, mastodon, pinterest, youtube, facebook, instagram, threads, tumblr, tiktok, twitch, vk, kick | ❌ navigateur requis |
| OAuth 1.0a HMAC-SHA1 | x | ❌ navigateur requis |

Multi-comptes : Facebook Pages, Instagram pro, Tumblr blogs → chaque channel = une intégration séparée (`connections()`). Async publish (3 phases) : bluesky, facebook, instagram, linkedin, mastodon, pinterest, reddit, threads, tiktok, x. maxLength : x=280, bluesky=300, telegram=4096, linkedin=3000, medium=100000…

---

## 9. Architecture services (ce qui tourne en arrière)

- **Scheduler** (`app/services/scheduler.py`) : thread daemon `postiz-scheduler`, tick toutes les 10 s → publie les `QUEUE` dues, resolve les `pendingData` (poll 20 s, max 90 checks), commentaires (`delay` en minutes), refresh tokens (marge 300 s). Lock global `_pending_lock`.
- **Publish** : `provider.post_pending → check_post_status → finalize_post` (async) ou `provider.post()` direct. Erreurs : `RefreshTokenError` (retry 1×), `Disconnect` (refreshNeeded), `BadBody` (ERROR permanent).
- **HTTP provider** : retries 429/5xx ×3, backoff 5 s.
- **Media** : `app/integrations/media.py` — downscale ≤6000 px (LinkedIn), chunks, `public_url` = `{BACKEND_URL}/media/public/<file>`.

---

## 10. Tests (scripts plats, PAS pytest)

```powershell
Set-Location $App
& $App\.venv\Scripts\python.exe tests\test_providers.py   # 55 tests offline → "ALL PROVIDER TESTS PASSED"
& $App\.venv\Scripts\python.exe tests\test_e2e.py         # 6 tests, recrée test_postiz.db → "ALL TESTS PASSED"
```
⚠️ cwd = racine (DB relative `test_postiz.db`). Aucun effet sur `postiz.db`.

---

## 11. Inspecter la DB (read-only)

```powershell
& $App\.venv\Scripts\python.exe -c "import sqlite3;c=sqlite3.connect('file:postiz.db?mode=ro',uri=True);print(c.execute('select id,state,error,releaseURL from post').fetchall())"
```
Tables : `organization, user, integration, post, media, errors`.

---

## 12. Recette agent "tout-en-un"

1. (Si port pris) §5.2. 
2. Health §5.3 → sinon lancer §5.1 + re-poll.
3. Login §6.1.
4. Connecter un compte credentials (bluesky/medium/telegram) §6.3A — sinon pas de publication possible sans OAuth humain.
5. Upload média optionnel §6.4 → créer post §6.5 → watcher §6.6.
6. Stop §5.4 en fin de session.

## 13. Pièges absolus

- ❌ Recréer `.venv` (déjà complet). ❌ Lancer sans `-WorkingDirectory` (DB/uploads absents).
- ❌ Attendre un résultat de publication dans `POST /posts` → poller.
- ❌ Tester le publish sans intégration connectée (404/409).
- ✅ JWT secret default `change-me` (OK en local). Token 7 j.
- ✅ Se méfier de la copie jumelle `E:\postiz\postiz-py` qui peut voler le port 8000.
- Les tokens providers ne sortent jamais de l'API (jamais dans `/integrations/list`).
