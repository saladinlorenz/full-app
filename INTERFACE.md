# INTERFACE.md — Étape 1 : Audit des interfaces des 4 apps

> Audit réalisé par lecture directe du code (aucune supposition).
> Chaque affirmation est vérifiable à la ligne/au fichier indiqué.
> Cet audit constate, il ne corrige rien (corrections = étapes suivantes).

Dernier passage : lecture de `pc_app/static/`, `coderr/local-dev-agent/web/`,
`edit pdf/pdfsurgeon/static/`, `youtube/youtube_clipper/web/`, `portal/`.

---

## 1. pc_app — « Local Chat » (chat LLM + pilote llama.cpp)

### Framework
- **Vanilla JS / CSS, aucun framework.** Servu par FastAPI (`pc_app/server.py`)
  : `GET /` renvoie `static/index.html`, `app.mount("/assets", StaticFiles(static/))`.
- **PWA** : `manifest.webmanifest` + `sw.js` (cache d'abord pour le shell
  `/`, `/assets/style.css`, `/assets/app.js`, `/icon.svg`, manifest).
- Thème **auto / dark / light** (persisté ; `state.ui.theme === "auto"` ligne 70 de `app.js`,
  `[data-theme="light"]` dans `style.css`).

### Écrans principaux (`static/index.html`, 905 lignes)
| Écran | Repère dans le code |
|-------|---------------------|
| Chat (composer, pièces jointes, streaming) | `<section class="chat" id="chat">` l.186, `#composer`, `#attachments` |
| Panneau latéral — **Fichiers** | `data-pane="files"` l.256 |
| Panneau — **PDF** (extraction) | `data-pane="pdf"` l.276 |
| Panneau — **Agent** (aider, sortie live) | `data-pane="agent"` l.350 |
| Panneau — **Logs** | `data-pane="logs"` l.388 |
| Panneau — **Réglages** (modèle, thème, web search…) | `data-pane="settings"` l.404 |
| Panneau — **API** (doc intégration) | `data-pane="api"` l.501 |
| Panneau — **À propos** (stats, système) | `data-pane="about"` l.614 |
| Modale PIN (`#pinModal`), menu modèles, toasts | dans `app.js` |

### Couleurs / polices / composants (`static/style.css`, 1 266 lignes)
Vraie **bibliothèque de tokens CSS** (variables `:root`) :
- Fonds : `--bg #080c13`, `--bg-soft #0c111b`, surfaces `#111827 → #26334e`
- Texte : `--text #e9eef8`, `--text-2 #a8b4c8`, `--text-3 #71809a`
- **Accent turquoise** `#5eead4` / `#2dd4bf` (+ violet `#a78bfa`)
- États : ok `#4ade80`, warn `#fbbf24`, danger `#f87171`
- Ombres, rayons (`8/12/16/22 px`)
- Polices : `"Segoe UI Variable Text", "Segoe UI", system-ui…` ;
  mono : `"Cascadia Code", "JetBrains Mono", Consolas…`
- Icônes : **SVG inline en `<symbol id="i-*">`** (~40 icônes trait, stroke 2)

### Problèmes constatés
| # | Problème | Preuve |
|---|----------|--------|
| P1 | **Fichier monolithique** : `app.js` = **3 906 lignes / 156 Ko**, un seul fichier, chargé d'un coup à chaque ouverture (hors cache) | `wc -l` ; SHELL de `sw.js` |
| P2 | `style.css` **60 Ko** / `index.html` **56 Ko** (sprite SVG tout inline) | tailles `ls` |
| P3 | **Polling permanent** : `setInterval` toutes les **4 200 ms** (`refreshStatus`) même quand rien ne change ; les logs et les stats sont rechargés à chaque tick si le panneau est ouvert | `app.js` l.738–764 (`}, 4200)`) |
| P4 | **Scan du dossier modèles toutes les ~34 s** (1 tick sur 8) : appel `/api/info` complet + reconstruction du `<select>` | l.741–756 |
| P5 | Polling jobs PDF à **850 ms** (correct mais non suspendu si l'onglet est masqué, à vérifier selon les chemins) | l.2309 |
| P6 | Incohérence mineure : le CSS est servi sous `/assets/style.css` alors que le fichier vit dans `static/` — deux chemins pour un même fichier (`/assets/…` et le mount) | `server.py` l.2476 |

---

## 2. coderr — « local-dev-agent » (console web)

### Framework
- **Vanilla JS / CSS** ; servi par `python main.py serve` (FastAPI) sur le port **8787**.
- Fichiers : `web/index.html` (351 l./19,6 Ko), `web/style.css` (671 l./28,7 Ko),
  `web/app.js` (612 l./24 Ko). **Pas de PWA, pas de sw.js.**

### Écrans principaux
| Écran | Repère |
|-------|--------|
| Sidebar de navigation | `<aside class="sidebar" aria-label="Navigation">` |
| Zone de conversation (welcome, input, send, stop, run) | `#welcome`, `#input`, `#send`, `#stop-btn`, `#run` |
| Panneau latéral à onglets : **Modèles / Contexte / Fichiers / Outils** | `data-tab="models|context|files|tools"` l.185–188 |
| Sélecteur de rôle + statut | `#role-select`, `#role-text`, `#status-dot`, `#status-text` |
| Scrim (overlay mobile) | `#scrim` |

### Couleurs / polices / composants
- Le CSS est **explicitement copié du design system de pc_app** (commentaire
  l.1–5 de `style.css` : « Design system repris de pc_app (Local Chat) :
  bleu-nuit + turquoise ») : **mêmes tokens** `#080c13`, accent `#5eead4`,
  mêmes polices Segoe UI Variable + Cascadia Code.
- Thème dark + `[data-theme="light"]`, persisté en `localStorage("lda.theme")`
  (script anti-FOUC dans `<head>` de `index.html`).
- Icônes : sprite SVG inline (`i-spark`, `i-send`, …) même style que pc_app.

### Problèmes constatés
| # | Problème | Preuve |
|---|----------|--------|
| C1 | **Polling agressif** : `setInterval(pollStatus, 800)` → ~1,25 requête/seconde en continu, sans pause si l'onglet est masqué (`document.hidden` non testé) | `app.js` l.612 |
| C2 | Duplication du design system : les tokens sont **copiés-collés** de pc_app au lieu d'être partagés (dérive inévitable à chaque modif de l'un des deux) | en-tête `style.css` |
| C3 | Pas de cache/évolutions : aucun `sw.js`, aucun versioning des assets (`style.css?x=`), revalidation complète à chaque visite | absence dans `web/` |

---

## 3. edit pdf — « PDFSurgeon » (éditeur PDF)

### Framework
- **Flask** (`app.py`, port **5100**) : `index()` renvoie `static/index.html`,
  `static_url_path="/static"` (l.69).
- Frontend : vanilla JS (`static/index.html` 355 l./16,3 Ko,
  `static/style.css` 320 l./13,3 Ko).

### Écrans principaux (onglets supérieurs)
`Pages · Search · Marks · Fields · Tools · Security · Batch` (`data-tab` l.53–60)
+ visionneuse centrale + panneau droit contextuel (`#panel-empty`, `#panel-text`
« Edit text » l.238–247) + bannière d'avertissement.

### Couleurs / polices / composants
- **Thème sombre uniquement**, **palette bleue différente** :
  `--bg #0f141b`, surfaces `#151c26/#1c2532`, accent **`#3ea6ff`** (+ `#2b8fe0`),
  ok `#37d67a`, warn `#ffb020`, danger `#ff5d5d`, radius unique `10px`.
- Police : `"Segoe UI", system-ui…, "Noto Sans Arabic", Tahoma` (support arabe).
- Tokens beaucoup plus pauvres que pc_app (9 variables vs ~30).

### Problèmes constatés
| # | Problème | Preuve |
|---|----------|--------|
| ⚠️ PDF1 | **Interface cassée** : `index.html` l.353 charge `<script src="/static/app.js">` — **ce fichier n'existe nulle part** dans `edit pdf/` (vérifié : `find "edit pdf" -name app.js` = 0 résultat ; `static/` ne contient que `index.html` et `style.css`). Tous les onglets, la visionneuse et les actions sont donc morts (404 JS). **C'est le point le plus grave de l'audit.** | ls + find |
| PDF2 | Palette incohérente avec les autres apps (bleu `#3ea6ff` vs turquoise `#5eead4`) | :root des deux CSS |
| PDF3 | `font-size: 15px` de base dans `:root` (les autres apps : 14 px pour youtube, défaut navigateur pour pc_app/coderr) | `style.css` l.16 |

---

## 4. youtube — « shorts-studio » (studio vidéo Remotion)

### Framework
- **React 18 + TypeScript + Vite + Tailwind CSS + shadcn/ui (Radix) + lucide-react**,
  serveur `tsx server.ts` (Express) port **5173**.
- LLM : Google GenAI (cloud) — n'utilise **pas** llama.cpp (audit Phase 0).

### Écrans principaux
15 routes React (`App.tsx` / `lib/navigation.ts`), groupées par intention :
`/` Studio · `/design` Design · `/cockpit` Cockpit · `/clips` · `/delivery`
Livraison · `/library` · `/moments` · `/montage` · `/podcast` · `/production`
· `/projects` · `/settings` · `/short-videos` · `/sources` · `/tts`.
+ CommandPalette, AgentPanel, AutopilotTracker, SetupAssistant (composants `components/`).

### Couleurs / polices / composants
- Tokens **Tailwind HSL** (`tailwind.config.ts`) : background `hsl(222 24% 9%)`
  (≅ `#0e141d`), **primary bleu `hsl(215 80% 55%)`**, border `hsl(215 18% 20%)`,
  success/warning dédiés ; `html class="dark"`, texte 14 px.
- Icônes `lucide-react`, composants shadcn/ui (`badge`, `button`, `slider`,
  `switch`, `progress`…), classes utilitaires `.panel/.field-label/.input-base`
  dans `src/index.css`.

### Problèmes constatés
| # | Problème | Preuve |
|---|----------|--------|
| Y1 | **Bundle unique de 1,03 Mo** (`web/dist/assets/index-DbkXXipj.js`) préconstruit le **17/11** alors que le `src/` a été modifié après (commits git plus récents dans le dépôt imbriqué) → build potentiellement **obsolète**, et non découpé (pas de code-splitting) | `ls -la dist/assets` + `git log` imbriqué |
| Y2 | Palette différente (bleu HSL vs turquoise des autres) | `tailwind.config.ts` |
| Y3 | En dev (`tsx server.ts`/Vite), le bundle source complet est recompilé à la volée — lourd au premier chargement | `package.json` scripts |

---

## 5. portal — portail unificateur (rappel, déjà optimisé hier)

- Vanilla, `portal/index.html` servi par la gateway ; palette propre
  (`#0d1117` + **accent rouge `#ff6b6b`**), incohérente avec les 4 apps.
- Bug de cohérence subsistant pour l'étape 3 : le portail est le seul à ne pas
  utiliser les tokens pc_app.

---

## 6. Synthèse transversale

### Cartographie des thèmes (constat, pas un choix)
| App | Fond | Accent | Base de tokens |
|-----|------|--------|----------------|
| pc_app | `#080c13` | turquoise `#5eead4` | complète (~30 vars) |
| coderr | `#080c13` (copié) | turquoise | copie de pc_app |
| PDFSurgeon | `#0f141b` | **bleu `#3ea6ff`** | pauvre (9 vars) |
| shorts-studio | `hsl(222 24% 9%)` | **bleu HSL** | Tailwind config |
| portal | `#0d1117` | **rouge `#ff6b6b`** | inline |

→ **3 accents différents, 4 fonds différents, aucune source partagée.**

### Classement des problèmes par gravité
1. **🔴 PDFSurgeon : `app.js` absent** → interface entièrement inactive.
2. **🟠 Bundle youtube `dist/` pré-construit (1,03 Mo) possiblement obsolète** vs `src/`.
3. **🟠 Pollings permanents** : coderr toutes les 800 ms, pc_app toutes les 4,2 s (scan modèles ~34 s, logs rechargés à chaque tick).
4. **🟡 4 palettes incohérentes** entre apps + portail.
5. **🟡 Fichiers monolithiques pc_app** : `app.js` 156 Ko, `index.html` 56 Ko, `style.css` 60 Ko, tout chargé d'un coup.
6. **🟢 Absence de cache/versioning statique** pour coderr et PDFSurgeon (pas de sw.js, pas de fingerprinting).
7. **🟢 Doublon de design system** coderr ↔ pc_app (copié-collé, dérive future).

### Ce que l'audit NE dit pas (faute de preuve)
- Les temps de chargement mesurés réellement (aucun serveur n'était lancé pendant l'audit — les lenteurs listées sont déduites de la taille des fichiers et des intervalles de polling constatés dans le code).
- L'état de marche effectif de l'UI PDFSurgeon (impossible sans relancer son serveur — mais le 404 de `/static/app.js` est certain : le fichier n'existe pas).

---

## 7. Préparer l'étape 2 (pour validation)

L'étape 2 demandée (« page d'accueil unique avec menu latéral + indicateurs
vert/rouge ») recoupe en grande partie le portail existant que j'ai optimisé
hier. Ce qu'il resterait à y ajouter, **sur ton accord** :
- le menu latéral actuel (Agent/Chat/Code/Vidéo/PDF) correspond déjà à la demande ;
- les **indicateurs vert/rouge par app** existent sur la page Statut — la question
  est de les remonter **aussi dans le menu latéral** (pastille sur chaque bouton) ;
- la source de vérité des indicateurs serait `GET /status` (déjà implémenté).

**Questions ouvertes avant de toucher à quoi que ce soit :**
1. PDFSurgeon : recréer un `app.js` fonctionnel relèverait de la *logique*
   (l'appeler « interface » est litigieux). Veux-tu que je le signale seulement,
   ou que je le restaure à l'étape 4 (optimisation) ?
2. Étendue de l'indicateur vert/rouge du portail : uniquement le menu latéral,
   ou aussi en badge sur chaque onglet ?
3. Validation du commit git du baseline (le dépôt racine est initialisé mais
   rien n'est commité faute d'autorisation — je recommande de valider le
   baseline **avant** l'étape 2).
