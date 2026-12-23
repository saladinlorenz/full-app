"use strict";

// Interface web — aucune logique métier : chaque action appelle l'API HTTP
// locale (agent.interfaces.http_app), qui délègue au noyau agent.core.

const $ = (id) => document.getElementById(id);

function icon(id) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "#" + id);
  svg.appendChild(use);
  return svg;
}
const chatBox = $("chat");            // conteneur des messages
const chatScroll = $("chat-scroll");  // zone défilante
const input = $("input");
const sendBtn = $("send");
const runBtn = $("run");
const confirmBar = $("confirm-bar");
const confirmText = $("confirm-text");
const statusDot = $("status-dot");
const statusText = $("status-text");
const roleText = $("role-text");

let renderedEvents = 0;
let lastExternalText = "";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function api(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}
const postJson = (path, body) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
const get = (path) => api(path);

function appendMsg(node) {
  chatBox.appendChild(node);
  const welcome = $("welcome");
  if (welcome) welcome.hidden = chatBox.children.length > 0;
  chatScroll.scrollTop = chatScroll.scrollHeight;
}

function systemLine(text, cls) {
  appendMsg(el("div", "msg " + (cls || "system"), text));
}

// ---------------------------------------------------------------- rendu

function actionCard(tool, detail) {
  const card = el("div", "msg action-card");
  card.appendChild(el("div", "card-title", "Action proposée : " + tool));
  let content = detail;
  try {
    const parsed = JSON.parse(detail);
    if (parsed.path) card.appendChild(el("div", "card-line", "chemin : " + parsed.path));
    card.appendChild(el("div", "card-line", "type : " + tool));
    content = parsed.content !== undefined ? parsed.content : JSON.stringify(parsed, null, 2);
  } catch (_) {}
  const preview = el("pre", "card-preview", (content || "").slice(0, 600));
  card.appendChild(preview);
  const full = el("pre", "card-full hidden", content || "");
  card.appendChild(full);
  const toggle = el("button", "card-toggle", "Voir le fichier complet");
  toggle.addEventListener("click", () => full.classList.toggle("hidden"));
  card.appendChild(toggle);
  appendMsg(card);
}

function renderEvent(event) {
  const d = event.data || {};
  switch (event.type) {
    case "thought": appendMsg(el("div", "msg thought", "Réflexion : " + d.text)); return;
    case "plan": {
      const box = el("div", "msg plan");
      box.appendChild(el("div", "label", "PLAN"));
      const ol = el("ol");
      (d.steps || []).forEach((s) => ol.appendChild(el("li", null, s)));
      box.appendChild(ol);
      appendMsg(box);
      return;
    }
    case "action": actionCard(d.tool, d.detail); return;
    case "result": appendMsg(el("pre", "msg result", d.text)); return;
    case "markdown": appendMsg(el("div", "msg answer", d.text)); return;
    case "ok": appendMsg(el("div", "msg ok", d.message)); return;
    case "error": appendMsg(el("div", "msg error", "Erreur : " + d.message)); return;
    case "confirm_required": appendMsg(el("div", "msg confirm", "Confirmation : " + d.action)); return;
    case "confirm_resolved": appendMsg(el("div", "msg confirm", d.approved ? "Confirmé." : "Refusé.")); return;
    case "external_prompt":
      $("external-text").value = "";
      systemLine("Modèle cloud : copie l'invite ci-dessous dans ton LLM externe, puis colle la réponse dans « Réponse externe ».");
      showPane("context");
      showPrompt(d.prompt);
      return;
    case "external_imported":
      systemLine("Réponse externe importée (" + d.kind + ").", "ok");
      return;
    case "done": appendMsg(el("div", "msg done", "— terminé —")); return;
    default: return;
  }
}

function showPrompt(prompt) {
  const box = el("div", "msg prompt");
  box.appendChild(el("div", "label", "Invite à copier"));
  box.appendChild(el("pre", null, prompt || ""));
  const copy = el("button", "card-toggle", "Copier");
  copy.addEventListener("click", () => navigator.clipboard.writeText(prompt || ""));
  box.appendChild(copy);
  appendMsg(box);
}

// --------------------------------------------------------------- statut

function setStatus(status) {
  statusText.textContent = status;
  const map = {
    running: "loading",
    awaiting_confirmation: "loading",
    awaiting_external: "loading",
    done: "ready",
    external_ready: "ready",
    error: "error",
    canceled: "error",
  };
  statusDot.className = "statusDot " + (map[status] || "");
  const busy = status === "running" || status === "awaiting_confirmation";
  sendBtn.disabled = busy;
  runBtn.disabled = busy;
}

let lastStatus = "idle";
async function pollStatus() {
  let state;
  try { state = await get("/api/status"); }
  catch (err) { statusText.textContent = "API injoignable"; statusDot.className = "statusDot error"; return; }

  setStatus(state.status);
  lastStatus = state.status;
  roleText.textContent = state.role ? " · rôle " + state.role : "";

  const events = state.events || [];
  for (let i = renderedEvents; i < events.length; i++) renderEvent(events[i]);
  renderedEvents = events.length;

  const pending = state.awaiting_confirmation;
  if (pending) {
    confirmText.textContent = "Exécuter : " + pending + " ?";
    confirmBar.classList.remove("hidden");
  } else {
    confirmBar.classList.add("hidden");
  }
}

// -------------------------------------------------------------- panneaux

function showPane(name) {
  document.querySelectorAll("[data-pane]").forEach((p) =>
    p.classList.toggle("visible", p.getAttribute("data-pane") === name)
  );
  document.querySelectorAll(".panelTabs [data-tab]").forEach((b) =>
    b.classList.toggle("active", b.getAttribute("data-tab") === name)
  );
  document.querySelectorAll(".sideNav [data-panel]").forEach((b) =>
    b.classList.toggle("active", b.getAttribute("data-panel") === name)
  );
  document.body.classList.add("panel-open");
  if (name === "models") { loadModel(); loadModels(); }
  if (name === "context") loadContext();
  if (name === "files") loadFiles();
}

function closePane() {
  document.body.classList.remove("panel-open");
  document.querySelectorAll(".sideNav [data-panel], .panelTabs [data-tab]").forEach((b) =>
    b.classList.remove("active")
  );
}

document.querySelectorAll(".sideNav [data-panel]").forEach((btn) =>
  btn.addEventListener("click", () => {
    showPane(btn.getAttribute("data-panel"));
    document.querySelector(".sidebar").classList.remove("open");
    $("scrim").classList.remove("show");
  })
);
document.querySelectorAll(".panelTabs [data-tab]").forEach((btn) =>
  btn.addEventListener("click", () => showPane(btn.getAttribute("data-tab")))
);
$("panelClose").addEventListener("click", closePane);
$("panelBtn").addEventListener("click", () => {
  if (document.body.classList.contains("panel-open")) closePane();
  else showPane((document.querySelector(".sideNav .active") || { getAttribute: () => "models" }).getAttribute("data-panel") || "models");
});
$("menuBtn").addEventListener("click", () => {
  document.querySelector(".sidebar").classList.add("open");
  $("scrim").classList.add("show");
});
$("scrim").addEventListener("click", () => {
  document.querySelector(".sidebar").classList.remove("open");
  $("scrim").classList.remove("show");
});

// --------------------------------------------------------------- thème

$("themeBtn").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("lda.theme", next); } catch (_) {}
});

// ------------------------------------------------- modèles (llama.cpp)

let availableModels = [];
let modelInfo = { roles: {}, default: "", env_default: "", effective: "", providers: {} };

const shortModel = (m) => {
  if (!m) return "—";
  const parts = m.split(/[\\/]/);
  return parts[parts.length - 1] || m;
};

function fillSelect(select, value) {
  const current = value || "";
  select.innerHTML = "";
  const envOpt = el("option", null, ".env (" + (modelInfo.env_default || "LLAMA_MODEL") + ")");
  envOpt.value = "";
  select.appendChild(envOpt);
  availableModels.forEach((m) => {
    const opt = el("option", null, shortModel(m));
    opt.value = m;
    select.appendChild(opt);
  });
  if (current && !availableModels.includes(current)) {
    const opt = el("option", null, shortModel(current) + " (hors liste)");
    opt.value = current;
    select.appendChild(opt);
  }
  if (availableModels.length === 0) {
    const none = el("option", null, "— serveur injoignable —");
    none.value = "__none__";
    none.disabled = true;
    select.appendChild(none);
  }
  select.value = current;
}

function buildModelMenu() {
  const menu = $("modelMenu");
  menu.innerHTML = "";
  const addItem = (value, label, sub, selected) => {
    const item = el("button", "menuItem" + (selected ? " selected" : ""));
    item.type = "button";
    item.appendChild(icon(selected ? "i-check" : "i-cpu"));
    const text = el("span", "menuText");
    text.appendChild(el("strong", null, label));
    if (sub) text.appendChild(el("small", null, sub));
    item.appendChild(text);
    item.addEventListener("click", () => {
      postJson("/api/models/select", { default: true, model: value })
        .then(loadModels)
        .catch((err) => systemLine("Erreur : " + err.message, "error"));
      menu.hidden = true;
      $("modelBtn").setAttribute("aria-expanded", "false");
    });
    menu.appendChild(item);
  };

  if (availableModels.length === 0) {
    const empty = el("div", "menuEmpty", modelInfo.reachable === false
      ? "Serveur injoignable — vérifie llama.cpp, puis rafraîchis."
      : "Aucun modèle listé.");
    menu.appendChild(empty);
  }
  addItem("", ".env (LLAMA_MODEL)", modelInfo.env_default || "—", !modelInfo.default);
  availableModels.forEach((m) =>
    addItem(m, shortModel(m), m === modelInfo.default ? "défaut actif" : "disponible", modelInfo.default === m)
  );
  menu.appendChild(el("div", "menuSep"));
  const settings = el("button", "menuItem");
  settings.type = "button";
  settings.appendChild(icon("i-settings"));
  settings.appendChild(el("span", "menuText")).appendChild(el("strong", null, "Réglages par rôle…"));
  settings.addEventListener("click", () => {
    showPane("models");
    menu.hidden = true;
    $("modelBtn").setAttribute("aria-expanded", "false");
  });
  menu.appendChild(settings);
}

$("modelBtn").addEventListener("click", (e) => {
  e.stopPropagation();
  const menu = $("modelMenu");
  const open = menu.hidden;
  if (open) buildModelMenu();
  menu.hidden = !open;
  $("modelBtn").setAttribute("aria-expanded", String(open));
});
document.addEventListener("click", (e) => {
  if (!$("modelMenu").hidden && !$("modelPicker").contains(e.target)) {
    $("modelMenu").hidden = true;
    $("modelBtn").setAttribute("aria-expanded", "false");
  }
});

function updateModelUI() {
  const role = $("role-select").value;
  const roleModel = modelInfo.roles[role] || "";
  const effective = roleModel || modelInfo.default || modelInfo.env_default || "?";

  // topbar : modèle par défaut
  $("topModel").textContent = modelInfo.default ? shortModel(modelInfo.default) : ".env (" + (modelInfo.env_default || "—") + ")";
  $("topMeta").textContent = modelInfo.reachable === false
    ? "serveur injoignable"
    : availableModels.length + " modèle(s) · cliquer pour changer";

  // badge : modèle effectif du rôle courant
  $("active-model-badge").textContent = "modèle : " + shortModel(effective);
  $("active-model-badge").title = effective;

  // sidebar
  $("sideModel").textContent = shortModel(modelInfo.effective || effective);
}

async function loadModels() {
  try {
    const d = await get("/api/models");
    availableModels = d.models || [];
    modelInfo = {
      roles: d.roles || {},
      default: d.default || "",
      env_default: d.env_default || "",
      effective: d.effective || "",
      providers: d.providers || {},
      reachable: d.reachable,
    };
    const line = $("model-server");
    if (d.reachable) {
      line.textContent = "✓ Serveur en ligne · " + availableModels.length + " modèle(s)";
      line.className = "serverLine ok";
    } else {
      line.textContent = "✗ " + (d.error || "Serveur injoignable");
      line.className = "serverLine err";
    }
    fillSelect($("default-model"), modelInfo.default);
    document.querySelectorAll("select[data-llm-role]").forEach((sel) => {
      fillSelect(sel, modelInfo.roles[sel.getAttribute("data-llm-role")] || "");
    });
    updateModelUI();
  } catch (err) {
    const line = $("model-server");
    line.textContent = "✗ " + err.message;
    line.className = "serverLine err";
  }
}

async function loadModel() {
  try {
    const m = await get("/api/model/status");
    document.querySelectorAll("select[data-role]").forEach((sel) => {
      const role = sel.getAttribute("data-role");
      if (m.roles && m.roles[role]) sel.value = m.roles[role];
    });
    $("cloud-enabled").checked = Boolean(m.cloud && m.cloud.enabled);
    if (m.task_provider) $("task-model").value = m.task_provider;
    if (m.llm) {
      modelInfo = {
        ...modelInfo,
        roles: m.llm.roles || {},
        default: m.llm.default || "",
        env_default: m.llm.env_default || "",
        effective: m.llm.effective || "",
      };
      updateModelUI();
    }
    const c = m.cloud || {};
    $("cloud").textContent =
      "activé            : " + (c.enabled ? "oui" : "non") +
      "\nrequêtes (jour) : " + c.requests_today + " / " + c.daily_limit_requests +
      "\ntokens (jour)   : " + c.tokens_today + " / " + c.daily_limit_tokens +
      "\nrestant         : " + c.requests_remaining + " req, " + c.tokens_remaining + " tok" +
      "\ndépassement     : " + (c.quota_exceeded ? "oui" : "non") +
      "\ndernier appel   : " + (c.last_call || "-") +
      "\ndernière erreur : " + (c.last_error || "-") +
      "\nréponses (cache): " + c.cache_hits;
  } catch (err) { $("cloud").textContent = "Erreur : " + err.message; }
}

// -------------------------------------------------------- autres panneaux

async function loadContext() {
  try {
    const ctx = await get("/api/context");
    const files = (ctx.files || []).map((f) => "  - " + f.path + " (" + (f.reasons || []).join("; ") + ")").join("\n") || "  (aucun)";
    const errors = (ctx.errors || []).map((e) => "  - " + e).join("\n") || "  (aucune)";
    const notes = (ctx.manual_items || []).map((n) => "  - #" + n.id + " [" + n.kind + "] " + n.label).join("\n") || "  (aucune)";
    const rag = (ctx.rag || []).map((r) => "  - [" + r.source + "] " + r.excerpt.slice(0, 80)).join("\n") || "  (aucun)";
    const sections = (ctx.sections || []).map((s) => "  - " + s.nom + ": " + s.tokens + (s.tronquee ? " [tronqué]" : "")).join("\n") || "  (aucune)";
    $("context").textContent =
      "tâche         : " + (ctx.task || "-") +
      "\nmodèle        : " + JSON.stringify((ctx.model || {}).roles || {}) +
      "\nbudget tokens : " + ctx.budget +
      "\nutilisés      : " + ctx.used +
      "\nrestants      : " + ctx.remaining +
      "\ntronquées     : " + ((ctx.truncated || []).join(", ") || "aucune") +
      "\n\nFichiers inclus :\n" + files +
      "\n\nErreurs incluses :\n" + errors +
      "\n\nNotes manuelles :\n" + notes +
      "\n\nExtraits RAG :\n" + rag +
      "\n\nMémoire projet (extrait) :\n" + (ctx.memory || "-").slice(0, 400) +
      "\n\nHistorique récent :\n" + (ctx.history || []).map((h) => "  - " + h.role + ": " + h.content.slice(0, 80)).join("\n") +
      "\n\nSections (tokens) :\n" + sections;
  } catch (err) { $("context").textContent = "Erreur : " + err.message; }
}

async function loadFiles() {
  try { const d = await get("/api/files"); $("files").textContent = d.tree || "(vide)"; }
  catch (err) { $("files").textContent = "Erreur : " + err.message; }
}

const refresh = {
  models: () => { loadModel(); loadModels(); },
  model: () => { loadModel(); loadModels(); },
  cloud: loadModel,
  context: loadContext,
  files: loadFiles,
};

// --------------------------------------------------------------- actions

function currentRequest(fallback) {
  const text = input.value.trim();
  return text || fallback;
}

async function doAction(act) {
  const req = currentRequest("");
  try {
    switch (act) {
      case "analyser": await postJson("/api/task/run", { role: "plan", request: req || "Analyse le projet", mode: "task" }); break;
      case "planifier": await postJson("/api/task/run", { role: "plan", request: req || "Planifie la tâche", mode: "task" }); break;
      case "rechercher": await postJson("/api/task/run", { role: "general", request: req || "Recherche dans le projet", mode: "task" }); break;
      case "build": await postJson("/api/task/run", { role: "build", request: req, provider: $("task-model").value, mode: "task" }); break;
      case "apply-plan": await postJson("/api/plan/apply", { request: req, plan: $("external-text").value }); break;
      case "apply-patch": await postJson("/api/patch/apply", { text: $("external-text").value }); break;
      case "tests": await postJson("/api/tests/run", {}); break;
      case "fix": await postJson("/api/task/run", { role: "build", request: "Corrige les erreurs récentes des tests", mode: "task" }); break;
      case "git-status": await postJson("/api/tool/run", { tool: "git_status" }); break;
      case "git-diff": await postJson("/api/tool/run", { tool: "git_diff" }); break;
      case "git-commit": await postJson("/api/tool/run", { tool: "git_commit", args: { message: req || "mise à jour" } }); break;
      case "adb-devices": await postJson("/api/tool/run", { tool: "adb_devices" }); break;
      case "adb-logcat": await postJson("/api/tool/run", { tool: "adb_logcat" }); break;
      case "show-context": showPane("context"); return;
      case "show-files": showPane("files"); return;
      case "stop": await postJson("/api/cancel", {}); break;
      default: return;
    }
    pollStatus();
  } catch (err) { systemLine("Erreur : " + err.message, "error"); }
}

document.querySelectorAll("[data-act]").forEach((btn) =>
  btn.addEventListener("click", () => doAction(btn.getAttribute("data-act")))
);

// --- modèles llama.cpp (sélecteurs du panneau) ---
document.querySelectorAll("select[data-llm-role]").forEach((sel) =>
  sel.addEventListener("change", () =>
    postJson("/api/models/select", { role: sel.getAttribute("data-llm-role"), model: sel.value })
      .then(loadModels)
      .catch((err) => systemLine("Erreur : " + err.message, "error"))
  )
);
$("default-model").addEventListener("change", (e) =>
  postJson("/api/models/select", { default: true, model: e.target.value })
    .then(loadModels)
    .catch((err) => systemLine("Erreur : " + err.message, "error"))
);
$("apply-custom-model").addEventListener("click", () => {
  const model = $("custom-model").value.trim();
  if (!model) return;
  postJson("/api/models/select", { default: true, model })
    .then(loadModels)
    .catch((err) => systemLine("Erreur : " + err.message, "error"));
});

// --- fournisseurs par rôle ---
document.querySelectorAll("select[data-role]").forEach((sel) =>
  sel.addEventListener("change", () =>
    postJson("/api/model/select", { role: sel.getAttribute("data-role"), provider: sel.value }).then(loadModel)
  )
);
$("cloud-enabled").addEventListener("change", (e) =>
  postJson("/api/model/select", { cloud_enabled: e.target.checked }).then(loadModel)
);
$("task-model").addEventListener("change", (e) =>
  postJson("/api/model/select", { task_provider: e.target.value })
);
$("role-select").addEventListener("change", updateModelUI);

// --- contexte ---
$("add-file").addEventListener("click", async () => {
  const path = $("add-file-path").value.trim();
  if (!path) return;
  const r = await postJson("/api/context/add-file", { path });
  systemLine(r.message);
  $("add-file-path").value = "";
  loadContext();
});

document.querySelectorAll("button[data-note]").forEach((btn) =>
  btn.addEventListener("click", async () => {
    const text = $("note-text").value.trim();
    if (!text) return;
    const kind = btn.getAttribute("data-note");
    const path = kind === "code" ? "/api/context/add-code" : "/api/context/add-note";
    const r = await postJson(path, { text, kind });
    systemLine("Ajouté au contexte (#" + r.id + " " + r.kind + ").", "ok");
    $("note-text").value = "";
    loadContext();
  })
);

async function renderExternal(info) {
  lastExternalText = $("external-text").value;
  $("external-result").classList.remove("hidden");
  $("external-kind").textContent = "Détecté : " + info.kind;
  const box = $("external-actions");
  box.innerHTML = "";
  const defs = {
    add_context: ["Ajouter au contexte", () => postJson("/api/context/add-note", { text: lastExternalText, kind: "external" }).then(loadContext)],
    apply_patch: ["Appliquer comme patch", () => postJson("/api/patch/apply", { text: lastExternalText }).then(pollStatus)],
    create_files: ["Créer les fichiers", () => postJson("/api/files/create", { text: lastExternalText }).then(pollStatus)],
    apply_plan: ["Appliquer comme plan", () => postJson("/api/plan/apply", { request: input.value.trim(), plan: lastExternalText }).then(pollStatus)],
    run_tests: ["Lancer les tests", () => postJson("/api/tests/run", {}).then(pollStatus)],
    keep_note: ["Garder comme note", () => postJson("/api/context/add-note", { text: lastExternalText, kind: "note" }).then(loadContext)],
  };
  (info.actions || []).forEach((key) => {
    const def = defs[key];
    if (!def) return;
    const b = el("button", "btn btnSmall", def[0]);
    b.type = "button";
    b.addEventListener("click", def[1]);
    box.appendChild(b);
  });
}

$("import-external").addEventListener("click", async () => {
  const text = $("external-text").value;
  if (!text.trim()) return;
  try { renderExternal(await postJson("/api/external/import", { text })); }
  catch (err) { systemLine("Erreur : " + err.message, "error"); }
});

document.querySelectorAll("[data-refresh]").forEach((btn) =>
  btn.addEventListener("click", () => refresh[btn.getAttribute("data-refresh")]())
);

// ------------------------------------------------------ cartes d'accueil

document.querySelectorAll(".promptCard[data-fill]").forEach((btn) =>
  btn.addEventListener("click", () => {
    input.value = btn.getAttribute("data-fill");
    input.focus();
  })
);

// ------------------------------------------------------------------ chat

async function submit(mode) {
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  appendMsg(el("div", "msg user", text));
  try {
    await postJson("/api/task/run", {
      role: $("role-select").value,
      request: text,
      provider: $("task-model").value,
      mode: mode,
    });
  } catch (err) { systemLine("Erreur : " + err.message, "error"); }
  pollStatus();
}

$("composer").addEventListener("submit", (e) => { e.preventDefault(); submit("chat"); });
runBtn.addEventListener("click", () => submit("task"));
$("accept").addEventListener("click", () => postJson("/api/action/confirm").then(pollStatus));
$("refuse").addEventListener("click", () => postJson("/api/action/reject").then(pollStatus));

// ------------------------------------------------------------------ init

pollStatus();
loadModel();
loadModels();
loadContext();
loadFiles();
showPane("models");
function schedulePoll() {
  // Optimisation (étape 4) : 800 ms seulement quand une tâche tourne,
  // 3 s au repos, pause totale quand l'onglet est masqué.
  const delay = (lastStatus === "running" || lastStatus === "awaiting_confirmation") ? 800 : 3000;
  setTimeout(async () => {
    if (!document.hidden) await pollStatus();
    schedulePoll();
  }, delay);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollStatus(); });
schedulePoll();
