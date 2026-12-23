/* =====================================================================
   PDFSurgeon — frontend (reconstruit à partir des routes Flask réelles
   de app.py et des ids de static/index.html ; aucun endpoint inventé).

   Routes utilisées (app.py) :
     GET  /api/health
     POST /api/upload                                   (multipart "file")
     POST /api/sessions/<sid>/unlock|close
     GET  /api/sessions/<sid>/info
     GET  /api/sessions/<sid>/pages/<p>/preview?dpi=   (PNG + X-PS-ROTATION)
     GET  /api/sessions/<sid>/pages/<p>/text
     POST /api/sessions/<sid>/pages/<p>/hit|edit|scan|ocr|annot
     GET  /api/sessions/<sid>/pages/<p>/annots
     POST /api/sessions/<sid>/find|replace|undo|redo
     POST /api/sessions/<sid>/pages/action
     GET  /api/sessions/<sid>/file/<name>?csrf=
     GET/POST /api/sessions/<sid>/fields
     POST /api/sessions/<sid>/security|optimize|merge (multipart "files")
     GET  /api/sessions/<sid>/download?csrf=&sanitize=&optimize=&dpi=&quality=&name=
     POST /api/batch/replace (multipart)  GET /api/batch/<jid>/download
     GET  /api/jobs/<jid>
   CSRF : en-tête X-PS-CSRF (check_csrf / check_csrf_get).
   ===================================================================== */
"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  sid: null,
  csrf: "",
  name: "",
  pages: 0,
  pageList: [],
  stats: {},
  security: {},
  fields: [],
  cur: 0,                 // page courante (0-based)
  dpi: 120,               // dpi de rendu du preview
  previewDpi: 120,        // dpi réel renvoyé par le serveur (entête X-PS-DPI)
  rotation: 0,
  zoom: 1,
  fitScale: 1,
  tool: "text",           // text | box | pan
  markTool: null,         // outil d'annotation armé (highlight/note/...)
  markColor: "yellow",
  sel: null,              // sélection scan : {x0,y0,x1,y1} en pixels preview
  words: [],              // mots OCR courants (rects preview)
  hit: null,              // dernier hit (word/line)
  selectedPages: new Set(),
  undoDepth: 0,
  redoDepth: 0,
};

/* ------------------------------------------------------------------ http */

async function api(path, opts = {}) {
  const headers = opts.headers || {};
  if (state.csrf && !("X-PS-CSRF" in headers)) headers["X-PS-CSRF"] = state.csrf;
  if (opts.json !== undefined) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.json);
    delete opts.json;
  }
  const res = await fetch(path, { ...opts, headers });
  let data = null;
  try { data = await res.json(); } catch (e) { /* réponse binaire ou vide */ }
  if (!res.ok) {
    const msg = (data && (data.error || data.description)) || `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return { data, res };
}

function formdata(pairs) {
  const fd = new FormData();
  for (const [k, v] of pairs) fd.append(k, v);
  return fd;
}

/* ------------------------------------------------------------------ ui */

function setStatus(text) { $("#status").textContent = text; }

let toastTimer = null;
function toast(msg, kind = "") {
  const t = $("#toast");
  t.textContent = msg;
  t.className = `toast ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), 4200);
  t.classList.remove("hidden");
}

function confirmDialog(title, text) {
  return new Promise((resolve) => {
    const m = $("#confirm-modal");
    $("#confirm-title").textContent = title;
    $("#confirm-text").textContent = text;
    m.classList.remove("hidden");
    const ok = $("#confirm-ok"), no = $("#confirm-cancel");
    const done = (v) => { m.classList.add("hidden"); ok.onclick = no.onclick = null; resolve(v); };
    ok.onclick = () => done(true);
    no.onclick = () => done(false);
  });
}

function showError(err) { toast(String(err.message || err), "danger"); setStatus("Error: " + err.message); }

function setDocUI(on) {
  $("#welcome").classList.toggle("hidden", on);
  $("#app").classList.toggle("hidden", !on);
  $("#btn-download").disabled = !on;
  $("#btn-close").disabled = !on;
  $("#stage-empty").classList.toggle("hidden", on);
}

function setUndoUI() {
  $("#btn-undo").disabled = state.undoDepth <= 0;
  $("#btn-redo").disabled = state.redoDepth <= 0;
}

/* ------------------------------------------------------------- open/close */

async function openPdfFile(file) {
  if (!file) return;
  setStatus("Opening " + file.name + "…");
  const fd = formdata([["file", file], ["csrf", ""]]);
  // upload ne requiert pas de csrf (pas encore de session)
  const res = await fetch("/api/upload", { method: "POST", body: fd });
  const data = await res.json();
  if (!res.ok || !data.ok) throw new Error(data.error || data.description || "Upload failed");
  state.sid = data.session;
  state.csrf = data.csrf;
  state.name = data.name;
  state.stats = data.stats || {};
  state.security = data.security || {};
  state.selectedPages.clear();
  $("#doc-name").textContent = data.name;
  if (data.needs_password) {
    $("#pw-modal").classList.remove("hidden");
    $("#pw-input").value = "";
    $("#pw-error").textContent = "";
    $("#pw-input").focus();
    setStatus("Password required");
    return;
  }
  setDocUI(true);
  await afterLoad(0);
}

async function unlockSubmit() {
  const pw = $("#pw-input").value;
  try {
    const { data } = await api(`/api/sessions/${state.sid}/unlock`, { method: "POST", json: { password: pw } });
    if (!data.ok) { $("#pw-error").textContent = data.error || "Wrong password"; return; }
    $("#pw-modal").classList.add("hidden");
    setDocUI(true);
    await afterLoad(0);
  } catch (e) {
    $("#pw-error").textContent = e.message;
  }
}

async function closeDoc() {
  if (!state.sid) return;
  if (!(await confirmDialog("Close document?", "Unsaved edits will be lost (the pristine upload was never overwritten)."))) return;
  try { await api(`/api/sessions/${state.sid}/close`, { method: "POST", json: {} }); } catch (e) { /* déjà fermé */ }
  Object.assign(state, { sid: null, csrf: "", name: "", pages: 0, pageList: [], cur: 0, words: [], sel: null, hit: null, undoDepth: 0, redoDepth: 0 });
  state.selectedPages.clear();
  $("#doc-name").textContent = "";
  setDocUI(false);
  setStatus("Ready");
}

async function afterLoad(pno) {
  await refreshInfo();
  state.pages = state.pageList.length || state.pages;
  goToPage(Math.min(pno, state.pages - 1));
  renderPageList();
  renderFields();
  renderSecurity();
  renderStats();
  setUndoUI();
  setStatus(`${state.name} — ${state.pages} page(s)`);
}

async function refreshInfo() {
  const { data } = await api(`/api/sessions/${state.sid}/info`);
  state.pageList = data.page_list || [];
  state.pages = data.pages;
  state.stats = data.stats || {};
  state.security = data.security || {};
  state.fields = data.fields || [];
  state.undoDepth = data.undo_depth || 0;
  state.redoDepth = data.redo_depth || 0;
  state.needsPassword = data.needs_password;
}

/* --------------------------------------------------------------- viewer */

async function goToPage(pno) {
  if (!state.sid || pno < 0 || pno >= state.pages) return;
  state.cur = pno;
  state.words = []; state.sel = null; state.hit = null;
  $("#page-ind").textContent = `${pno + 1} / ${state.pages}`;
  $("#panel-text").classList.add("hidden");
  $("#panel-scan").classList.add("hidden");
  $("#panel-empty").classList.remove("hidden");
  await renderPreview();
  renderAnnotList();
  highlightSelectedPages();
}

async function renderPreview() {
  const url = `/api/sessions/${state.sid}/pages/${state.cur}/preview?dpi=${state.dpi}`;
  const res = await fetch(url, { headers: { "X-PS-CSRF": state.csrf } });
  if (!res.ok) throw new Error("preview " + res.status);
  state.previewDpi = parseInt(res.headers.get("X-PS-DPI") || String(state.dpi), 10);
  state.rotation = parseInt(res.headers.get("X-PS-ROTATION") || "0", 10);
  const blob = await res.blob();
  const old = $("#page-img").src;
  $("#page-img").src = URL.createObjectURL(blob);
  if (old && old.startsWith("blob:")) URL.revokeObjectURL(old);
  $("#page-img").onload = () => { applyZoom(); };
}

function applyZoom() {
  const img = $("#page-img");
  const w = img.naturalWidth * state.zoom;
  const h = img.naturalHeight * state.zoom;
  const wrap = $("#page-wrap");
  wrap.style.width = w + "px";
  wrap.style.height = h + "px";
  img.style.width = w + "px";
  img.style.height = h + "px";
  const cv = $("#overlay");
  cv.width = w; cv.height = h;
  drawOverlay();
}

function fitPage() {
  const img = $("#page-img");
  const stage = $("#stage");
  if (!img.naturalWidth) return;
  const scale = Math.min((stage.clientWidth - 32) / img.naturalWidth, (stage.clientHeight - 32) / img.naturalHeight, 1);
  state.zoom = scale || 1;
  $("#zoom-ind").textContent = Math.round(state.zoom * 100) + "%";
  applyZoom();
}

/* pixel preview -> coordonnées dans l'image affichée (zoom) */
function toScreen(rect) {
  const s = state.zoom;
  return [rect[0] * s, rect[1] * s, rect[2] * s, rect[3] * s];
}

function drawOverlay() {
  const cv = $("#overlay");
  const ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, cv.width, cv.height);
  // mots OCR
  if (state.words.length) {
    ctx.strokeStyle = "rgba(89,167,255,.85)"; ctx.lineWidth = 1;
    for (const w of state.words) {
      const [x0, y0, x1, y1] = toScreen(w.rect);
      ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    }
  }
  // sélection scan
  if (state.sel) {
    ctx.fillStyle = "rgba(255,224,58,.25)";
    ctx.strokeStyle = "#ffe03a"; ctx.lineWidth = 2;
    const [x0, y0, x1, y1] = toScreen([state.sel.x0, state.sel.y0, state.sel.x1, state.sel.y1]);
    ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
  }
}

/* ----------------------------------------------------- page interactions */

function previewPixelFromEvent(e) {
  const img = $("#page-img");
  const r = img.getBoundingClientRect();
  const k = state.previewDpi / 72; // page pt -> pixels preview
  const x = (e.clientX - r.left) / state.zoom;
  const y = (e.clientY - r.top) / state.zoom;
  return { x, y };
}

let drag = null;

$("#stage").addEventListener("mousedown", (e) => {
  if (!state.sid) return;
  if (state.tool === "pan") return;
  if (state.markTool || state.tool === "box") {
    const p = previewPixelFromEvent(e);
    drag = { x0: p.x, y0: p.y, x1: p.x, y1: p.y };
    e.preventDefault();
  }
});

window.addEventListener("mousemove", (e) => {
  if (!drag) return;
  const p = previewPixelFromEvent(e);
  drag.x1 = p.x; drag.y1 = p.y;
  state.sel = normBox(drag);
  drawOverlay();
});

window.addEventListener("mouseup", async (e) => {
  if (!drag) return;
  const d = drag; drag = null;
  const box = normBox(d);
  const small = Math.abs(box.x1 - box.x0) < 4 || Math.abs(box.y1 - box.y0) < 4;
  if (state.markTool) {
    await applyMark(box, small);
    return;
  }
  if (state.tool === "box" && !small) {
    openScanPanel(box);
    return;
  }
  if (state.tool === "text") {
    await hitText(previewPixelFromEvent(e));
  }
});

function normBox(d) {
  return { x0: Math.min(d.x0, d.x1), y0: Math.min(d.y0, d.y1), x1: Math.max(d.x0, d.x1), y1: Math.max(d.y0, d.y1) };
}

async function hitText(p) {
  try {
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/hit`, {
      method: "POST", json: { x: p.x, y: p.y, dpi: state.previewDpi },
    });
    state.hit = data;
    if (!data.word && !data.line) { setStatus("No text here — try OCR for scans"); return; }
    openTextPanel(data);
  } catch (e) { showError(e); }
}

/* --------------------------------------------------------- text editing */

let editSel = null; // {line_index, word_index}

function openTextPanel(hit) {
  $("#panel-empty").classList.add("hidden");
  $("#panel-scan").classList.add("hidden");
  $("#panel-text").classList.remove("hidden");
  const kind = hit.word ? "word" : "line";
  $("#text-kind").textContent = kind;
  $$("#text-mode button").forEach((b) => b.classList.toggle("active", b.dataset.mode === kind));
  const target = hit.word || hit.line;
  $("#text-input").value = target.text || "";
  editSel = {
    kind,
    line_index: (hit.word ? hit.word.line : hit.line.index),
    word_index: hit.word ? hit.word.index : null,
  };
  $("#text-info").textContent =
    `line ${editSel.line_index + 1}${kind === "word" ? " · word " + (editSel.word_index + 1) : ""}` +
    (hit.line && hit.line.rtl ? " · RTL" : "");
  $("#text-warnings").textContent = "";
  loadLines();
}

async function loadLines() {
  try {
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/text`);
    $("#line-list").innerHTML = (data.lines || []).map((ln, i) =>
      `<div class="row-line" data-line="${i}" style="cursor:pointer"><small>${i + 1}</small> ${escapeHtml(ln.text || "")}</div>`
    ).join("") || '<p class="muted">No text layer on this page.</p>';
    $$("#line-list .row-line").forEach((el) => el.addEventListener("click", () => {
      const ln = data.lines[parseInt(el.dataset.line, 10)];
      editSel = { kind: "line", line_index: ln.index !== undefined ? ln.index : parseInt(el.dataset.line, 10), word_index: null };
      $("#text-input").value = ln.text || "";
      $$("#text-mode button").forEach((b) => b.classList.toggle("active", b.dataset.mode === "line"));
      $("#text-kind").textContent = "line";
    }));
  } catch (e) { /* silencieux : liste informative */ }
}

async function applyTextEdit() {
  if (!editSel) return;
  const payload = {
    kind: editSel.kind,
    line_index: editSel.line_index,
    text: $("#text-input").value,
    align: $("#text-align").value || null,
    remove_graphics: $("#text-rgfx").checked,
    dpi: state.previewDpi,
  };
  if (editSel.kind === "word") payload.word_index = editSel.word_index;
  try {
    setStatus("Applying edit…");
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/edit`, { method: "POST", json: payload });
    state.undoDepth = data.undo_depth || state.undoDepth;
    setUndoUI();
    await renderPreview();
    const warn = (data.warnings || [])[0];
    $("#text-warnings").textContent = warn || "";
    toast(warn ? "Applied (with warning)" : "Text replaced", warn ? "warn" : "ok");
    setStatus("Edit applied");
  } catch (e) { showError(e); }
}

/* ---------------------------------------------------------- scan editing */

function openScanPanel(box) {
  state.sel = box;
  drawOverlay();
  $("#panel-empty").classList.add("hidden");
  $("#panel-text").classList.add("hidden");
  $("#panel-scan").classList.remove("hidden");
  $("#scan-box-label").textContent = `${Math.round(box.x1 - box.x0)}×${Math.round(box.y1 - box.y0)} px`;
  $("#scan-warnings").textContent = "";
  $("#scan-words").innerHTML = '<span class="muted">Run OCR to list words.</span>';
}

async function applyScan(mode) {
  if (!state.sel) return;
  const box = [state.sel.x0, state.sel.y0, state.sel.x1, state.sel.y1];
  const payload = {
    mode: mode || $("#scan-mode").value,
    box,
    dpi: state.previewDpi,
    text: $("#scan-text").value,
    blend: $("#scan-blend").checked,
    refresh_text_layer: $("#scan-layer").checked,
    langs: $("#scan-langs").value,
    engine: $("#scan-engine").value || null,
  };
  try {
    setStatus("Scan edit…");
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/scan`, { method: "POST", json: payload });
    state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
    await renderPreview();
    $("#scan-warnings").textContent = (data.warnings || []).join(" · ");
    toast(`Scan ${payload.mode}: ${data.words_replaced} word(s)`, "ok");
    setStatus("Scan edit applied");
  } catch (e) { showError(e); }
}

async function ocrBox() {
  if (!state.sel) return;
  await runOcr([state.sel.x0, state.sel.y0, state.sel.x1, state.sel.y1]);
}

async function runOcr(box) {
  try {
    setStatus("OCR… (may take a while)");
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/ocr`, {
      method: "POST", json: { dpi: 300, langs: $("#scan-langs").value, engine: $("#scan-engine").value || null, box: box || null },
    });
    if (!data.ok) throw new Error((data.error || "OCR failed") + (data.hint ? " — " + data.hint : ""));
    state.words = data.words || [];
    drawOverlay();
    $("#scan-words").innerHTML = state.words.slice(0, 80).map((w, i) =>
      `<span class="chip" data-w="${i}" title="conf ${w.conf}">${escapeHtml(w.text)}</span>`).join("") || '<span class="muted">No word.</span>';
    $$("#scan-words .chip").forEach((el) => el.addEventListener("click", () => {
      const w = state.words[parseInt(el.dataset.w, 10)];
      state.sel = { x0: w.rect[0], y0: w.rect[1], x1: w.rect[2], y1: w.rect[3] };
      drawOverlay();
      $("#scan-text").value = w.text;
    }));
    toast(`OCR ${data.engine || "?"}: ${data.word_count} mot(s), conf ${data.mean_confidence}%`, "ok");
    setStatus("OCR done");
  } catch (e) { showError(e); }
}

/* ------------------------------------------------------------ marks tab */

async function applyMark(box, small) {
  const tool = state.markTool;
  const p = (b) => [b.x0, b.y0, b.x1, b.y1];
  const text = $("#mark-text").value;
  let json = { dpi: state.previewDpi, color: state.markColor, text };
  if (tool === "highlight") { if (small) return; json.action = "highlight"; json.box = p(box); }
  else if (tool === "note") { json.action = "note"; json.box = p(box); }
  else if (tool === "rect") { if (small) return; json.action = "rect"; json.box = p(box); }
  else if (tool === "line") { if (small) return; json.action = "line"; json.p0 = [box.x0, box.y0]; json.p1 = [box.x1, box.y1]; }
  else if (tool === "stamp") { json.action = "stamp"; json.box = p(box); }
  else if (tool === "freetext") { if (small) return; json.action = "freetext"; json.box = p(box); }
  else return;
  try {
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/annot`, { method: "POST", json });
    state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
    await renderPreview();
    renderAnnots(data.annots);
    setStatus("Annotation added");
  } catch (e) { showError(e); }
}

async function renderAnnotList() {
  try {
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/annots`);
    renderAnnots(data.annots || []);
  } catch (e) { renderAnnots([]); }
}

function renderAnnots(annots) {
  const list = $("#annot-list");
  if (!annots.length) { list.innerHTML = '<p class="muted">No annotation on this page.</p>'; return; }
  list.innerHTML = annots.map((a) =>
    `<div class="annot-row"><span>${a.type} #${a.index}${a.content ? " — " + escapeHtml(String(a.content).slice(0, 40)) : ""}</span>` +
    `<button class="btn small danger" data-del="${a.index}">✕</button></div>`).join("");
  list.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", async () => {
    try {
      const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/annot`, {
        method: "POST", json: { action: "delete", index: parseInt(b.dataset.del, 10) },
      });
      renderAnnots(data.annots || []);
      await renderPreview();
    } catch (e) { showError(e); }
  }));
}

async function highlightAllFound() {
  const q = $("#q-find").value.trim();
  if (!q) { toast("Type text in the Search tab first", "warn"); return; }
  try {
    const { data } = await api(`/api/sessions/${state.sid}/pages/${state.cur}/annot`, {
      method: "POST", json: { action: "search_highlight", query: q, color: state.markColor, ...searchOpts() },
    });
    renderAnnots(data.annots || []);
    await renderPreview();
    toast("Matching words highlighted on this page", "ok");
  } catch (e) { showError(e); }
}

/* ------------------------------------------------------------ search tab */

function searchOpts() {
  return {
    case_sensitive: $("#opt-case").checked,
    arabic_folding: $("#opt-arabic").checked,
    strip_accents: $("#opt-accents").checked,
    whole_word: $("#opt-word").checked,
    regex: $("#opt-regex").checked,
  };
}

async function runFind() {
  const query = $("#q-find").value.trim();
  if (!query) return;
  try {
    setStatus("Searching…");
    const { data } = await api(`/api/sessions/${state.sid}/find`, { method: "POST", json: { query, pages: "all", ...searchOpts() } });
    $("#find-summary").textContent = `${data.count} match(es)`;
    $("#find-results").innerHTML = (data.matches || []).slice(0, 200).map((m) =>
      `<div class="match" data-page="${m.page}" data-line="${m.line}"><b>p.${m.page + 1}</b> ${escapeHtml((m.text || "").slice(0, 90))}</div>`).join("")
      || '<p class="muted">No match.</p>';
    $$("#find-results .match").forEach((el) => el.addEventListener("click", () => goToPage(parseInt(el.dataset.page, 10))));
    setStatus("Done");
  } catch (e) { showError(e); }
}

async function runReplace(apply) {
  const query = $("#q-find").value.trim();
  if (!query) return;
  if (apply && !(await confirmDialog("Replace everywhere?", "All pages will be modified. Undo stays available."))) return;
  try {
    setStatus(apply ? "Replacing…" : "Previewing…");
    const { data } = await api(`/api/sessions/${state.sid}/replace`, {
      method: "POST", json: { query, replacement: $("#q-replace").value, apply, ...searchOpts() },
    });
    if (!data.applied) {
      $("#find-summary").textContent = `${data.lines} line(s), ${data.replacements} replacement(s) (preview)`;
      $("#find-results").innerHTML = (data.preview || []).map((u) =>
        `<div class="match"><b>p.${u.page + 1}</b> ${escapeHtml((u.before || "").slice(0, 60))} → ${escapeHtml((u.after || "").slice(0, 60))}</div>`).join("");
    } else {
      $("#find-summary").textContent = `Applied: ${data.replacements} replacement(s) on ${data.lines} line(s)`;
      state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
      await goToPage(state.cur);
      toast("Replacements applied", "ok");
    }
    setStatus("Done");
  } catch (e) { showError(e); }
}

/* ------------------------------------------------------------- pages tab */

function renderPageList() {
  const list = $("#page-list");
  list.innerHTML = state.pageList.map((p) =>
    `<div class="page-thumb${state.selectedPages.has(p.index) ? " selected" : ""}" data-p="${p.index}" title="${p.width}×${p.height}pt · ${p.text_len ? p.text_len + " chars" : "scan"} · rot ${p.rotation}°">
       <span class="num">${p.index + 1}</span>
       <img loading="lazy" alt="" data-prev="${p.index}">
     </div>`).join("");
  list.querySelectorAll(".page-thumb").forEach((el) => {
    el.addEventListener("click", (e) => {
      const i = parseInt(el.dataset.p, 10);
      if (e.ctrlKey || e.metaKey) {
        state.selectedPages.has(i) ? state.selectedPages.delete(i) : state.selectedPages.add(i);
        el.classList.toggle("selected");
      } else {
        state.selectedPages.clear();
        highlightSelectedPages();
        goToPage(i);
      }
    });
    const img = el.querySelector("img");
    const pno = parseInt(el.dataset.p, 10);
    thumbnailFor(pno).then((u) => { if (u) img.src = u; });
  });
}

function highlightSelectedPages() {
  $$("#page-list .page-thumb").forEach((el) => el.classList.toggle("selected", state.selectedPages.has(parseInt(el.dataset.p, 10))));
}

const _thumbCache = new Map();
async function thumbnailFor(pno) {
  if (_thumbCache.has(pno)) return _thumbCache.get(pno);
  try {
    const res = await fetch(`/api/sessions/${state.sid}/pages/${pno}/preview?dpi=48`, { headers: { "X-PS-CSRF": state.csrf } });
    if (!res.ok) return null;
    const url = URL.createObjectURL(await res.blob());
    _thumbCache.set(pno, url);
    return url;
  } catch (e) { return null; }
}

function selectedPnos() {
  return state.selectedPages.size ? Array.from(state.selectedPages).sort((a, b) => a - b) : null;
}

async function pagesAction(action, extra = {}) {
  const pnos = selectedPnos();
  if (!pnos && ["delete", "duplicate", "rotate", "flatten", "extract", "move_up", "move_down"].includes(action)) {
    toast("Ctrl+click page(s) to select first", "warn"); return;
  }
  if (action === "delete" && !(await confirmDialog("Delete pages?", `${pnos.length} page(s) will be removed. Undo available.`))) return;
  const json = { action, pnos: pnos || [], ...extra };
  try {
    setStatus(action + "…");
    const { data } = await api(`/api/sessions/${state.sid}/pages/action`, { method: "POST", json });
    if (data.download) {
      const a = document.createElement("a");
      a.href = data.download + (data.download.includes("?") ? "&" : "?") + "csrf=" + encodeURIComponent(state.csrf);
      a.click();
      setStatus("Extracted");
      return;
    }
    state.pageList = data.page_list || state.pageList;
    state.pages = data.page_count ?? state.pages;
    state.undoDepth = data.undo_depth || state.undoDepth;
    state.selectedPages.clear();
    setUndoUI();
    if (state.cur >= state.pages) state.cur = state.pages - 1;
    renderPageList();
    await goToPage(state.cur);
    setStatus(action + " done");
  } catch (e) { showError(e); }
}

/* -------------------------------------------------------------- fields tab */

function renderFields() {
  const box = $("#field-list");
  if (!state.fields.length) { box.innerHTML = '<p class="muted">No form fields.</p>'; return; }
  box.innerHTML = state.fields.map((f, i) => {
    const name = escapeHtml(f.name || ("field_" + i));
    if (f.type === "choice" && Array.isArray(f.choices)) {
      return `<label class="field"><span>p.${f.page + 1} · ${name}</span><select data-f="${i}">` +
        f.choices.map((c) => `<option ${c === f.value ? "selected" : ""}>${escapeHtml(String(c))}</option>`).join("") + "</select></label>";
    }
    return `<label class="field"><span>p.${f.page + 1} · ${name}</span><input data-f="${i}" value="${escapeHtml(String(f.value ?? ""))}" ${f.read_only ? "disabled" : ""}></label>`;
  }).join("");
}

async function saveFields() {
  const values = {};
  $$("#field-list [data-f]").forEach((el) => {
    const f = state.fields[parseInt(el.dataset.f, 10)];
    if (f && f.name) values[f.name] = el.value;
  });
  try {
    const { data } = await api(`/api/sessions/${state.sid}/fields`, { method: "POST", json: { values } });
    state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
    const n = Object.values(data.applied || {}).filter(Boolean).length;
    toast(`${n} field(s) updated`, "ok");
    await refreshInfo(); renderFields();
  } catch (e) { showError(e); }
}

/* ------------------------------------------------------------- security tab */

function renderSecurity() {
  const s = state.security || {};
  $("#security-state").innerHTML =
    `<div>Encrypted: <b>${s.encrypted ? "yes" : "no"}</b></div>` +
    `<div>Methods: <b>${escapeHtml(String(s.method || "-"))}</b></div>` +
    `<div>Permissions: <b>${escapeHtml(String(s.permissions ?? "-"))}</b></div>`;
}

async function securityAction(action, json) {
  try {
    setStatus(action + "…");
    const { data } = await api(`/api/sessions/${state.sid}/security`, { method: "POST", json: { action, ...json } });
    state.security = data.security || state.security;
    state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
    renderSecurity();
    toast(`Security ${action} done`, "ok");
    setStatus("Done");
  } catch (e) { showError(e); }
}

/* -------------------------------------------------------------- tools tab */

async function runOptimize() {
  try {
    setStatus("Optimising…");
    const { data } = await api(`/api/sessions/${state.sid}/optimize`, {
      method: "POST", json: { dpi: parseInt($("#opt-dpi").value, 10) || 150, quality: parseInt($("#opt-quality").value, 10) || 80, subset: $("#opt-subset").checked },
    });
    const before = (state.stats && state.stats.size_bytes) || 0;
    $("#optimize-report").textContent =
      `Images downsampled: ${data.images_downsampled} · fonts subset: ${data.fonts_subset} · size after: ${fmtBytes(data.size_after)}` +
      (before ? ` (was ${fmtBytes(before)})` : "") + ((data.warnings || []).length ? " · " + data.warnings.join("; ") : "");
    state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
    await refreshInfo(); renderStats();
    setStatus("Optimised");
  } catch (e) { showError(e); }
}

async function mergeInto(files) {
  if (!files.length) return;
  const fd = formdata([["csrf", state.csrf], ...Array.from(files).map((f) => ["files", f])]);
  try {
    setStatus("Merging…");
    const { data } = await api(`/api/sessions/${state.sid}/merge`, { method: "POST", body: fd });
    state.pageList = data.page_list || state.pageList;
    state.pages = data.page_count ?? state.pages;
    state.undoDepth = data.undo_depth || state.undoDepth; setUndoUI();
    renderPageList();
    toast(`${data.added} page(s) appended`, "ok");
    setStatus("Merged");
  } catch (e) { showError(e); }
  $("#merge-files").value = "";
}

function renderStats() {
  const s = state.stats || {};
  $("#doc-stats").innerHTML = Object.entries(s).map(([k, v]) =>
    `<div>${escapeHtml(k)}: <b>${typeof v === "number" && k.includes("size") ? fmtBytes(v) : escapeHtml(String(v))}</b></div>`).join("");
}

/* -------------------------------------------------------------- download */

async function downloadDoc() {
  const url = `/api/sessions/${state.sid}/download?csrf=${encodeURIComponent(state.csrf)}&name=${encodeURIComponent(state.name)}`;
  const a = document.createElement("a");
  a.href = url; a.download = state.name;
  document.body.appendChild(a); a.click(); a.remove();
  setStatus("Download started");
}

/* ---------------------------------------------------------------- batch */

async function runBatch(files) {
  if (!files.length) { toast("Select files first", "warn"); return; }
  const fd = formdata([
    ["query", $("#batch-find").value], ["replacement", $("#batch-replace").value],
    ["arabic_folding", $("#batch-arabic").checked ? "1" : "0"],
    ["strip_accents", $("#batch-accents").checked ? "1" : "0"],
    ["whole_word", $("#batch-word").checked ? "1" : "0"],
    ...Array.from(files).map((f) => ["files", f]),
  ]);
  try {
    const { data } = await api("/api/batch/replace", { method: "POST", body: fd });
    pollJob(data.job);
  } catch (e) { showError(e); }
}

async function pollJob(jid) {
  const bar = $("#batch-progress"); bar.classList.remove("hidden");
  const t0 = Date.now();
  const tick = async () => {
    try {
      const { data } = await api(`/api/jobs/${jid}`);
      const p = Math.round((data.progress || 0) * 100);
      bar.querySelector(".bar").style.width = p + "%";
      bar.querySelector(".label").textContent = `${p}% — ${data.message || data.status}`;
      if (data.status === "done") {
        const res = data.result || {};
        $("#batch-download").classList.remove("hidden");
        $("#batch-download").href = res.download || `/api/batch/${jid}/download`;
        $("#batch-report").innerHTML = (res.files || []).map((f) =>
          `<div class="match"><b>${escapeHtml(f.file)}</b> ${f.ok ? `${f.lines} line(s), ${f.replacements} repl.` : "ERROR: " + escapeHtml(f.error || "")}</div>`).join("");
        setStatus("Batch finished");
        return;
      }
      if (data.status === "error") { showError(new Error(data.error || "batch failed")); bar.classList.add("hidden"); return; }
      if (Date.now() - t0 > 10 * 60 * 1000) { bar.classList.add("hidden"); return; }
      setTimeout(tick, 1000);
    } catch (e) { showError(e); bar.classList.add("hidden"); }
  };
  tick();
}

/* ------------------------------------------------------------- undo/redo */

async function undoRedo(dir) {
  try {
    const { data } = await api(`/api/sessions/${state.sid}/${dir}`, { method: "POST", json: {} });
    if (!data.ok) { toast(data.error || "nothing to " + dir, "warn"); return; }
    state.undoDepth = data.undo_depth; state.redoDepth = data.redo_depth;
    setUndoUI();
    _thumbCache.forEach((u) => URL.revokeObjectURL(u)); _thumbCache.clear();
    await refreshInfo();
    renderPageList();
    await goToPage(Math.min(state.cur, state.pages - 1));
    setStatus(dir + " done");
  } catch (e) { showError(e); }
}

/* ---------------------------------------------------------------- utils */

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtBytes(n) {
  if (typeof n !== "number") return String(n);
  if (n > 1048576) return (n / 1048576).toFixed(1) + " MB";
  if (n > 1024) return (n / 1024).toFixed(1) + " KB";
  return n + " B";
}

/* ----------------------------------------------------------------- init */

function bindUI() {
  // topbar
  $("#btn-open").addEventListener("click", () => $("#file-input").click());
  $("#file-input").addEventListener("change", async (e) => { try { await openPdfFile(e.target.files[0]); } catch (err) { showError(err); } e.target.value = ""; });
  $("#dropzone").addEventListener("click", () => $("#file-input").click());
  $("#dropzone").addEventListener("dragover", (e) => { e.preventDefault(); $("#dropzone").classList.add("drag"); });
  $("#dropzone").addEventListener("dragleave", () => $("#dropzone").classList.remove("drag"));
  $("#dropzone").addEventListener("drop", async (e) => {
    e.preventDefault(); $("#dropzone").classList.remove("drag");
    const f = e.dataTransfer.files[0];
    if (f) { try { await openPdfFile(f); } catch (err) { showError(err); } }
  });
  $("#btn-download").addEventListener("click", () => downloadDoc().catch(showError));
  $("#btn-undo").addEventListener("click", () => undoRedo("undo"));
  $("#btn-redo").addEventListener("click", () => undoRedo("redo"));
  $("#btn-close").addEventListener("click", () => closeDoc().catch(showError));
  $("#pw-ok").addEventListener("click", unlockSubmit);
  $("#pw-cancel").addEventListener("click", () => { $("#pw-modal").classList.add("hidden"); closeDocSilently(); });
  $("#pw-input").addEventListener("keydown", (e) => { if (e.key === "Enter") unlockSubmit(); });

  // tabs
  $$("#tabs .tab").forEach((b) => b.addEventListener("click", () => {
    $$("#tabs .tab").forEach((x) => x.classList.toggle("active", x === b));
    $$(".tab-body").forEach((el) => el.classList.add("hidden"));
    $("#tab-" + b.dataset.tab).classList.remove("hidden");
  }));

  // viewer toolbar
  $$("#tools .tool").forEach((b) => b.addEventListener("click", () => {
    state.tool = b.dataset.tool; state.markTool = null;
    $$("#tools .tool").forEach((x) => x.classList.toggle("active", x === b));
    $$("#tab-marks [data-tool]").forEach((x) => x.classList.remove("active"));
  }));
  $("#btn-prev").addEventListener("click", () => goToPage(state.cur - 1));
  $("#btn-next").addEventListener("click", () => goToPage(state.cur + 1));
  $("#btn-zoom-in").addEventListener("click", () => { state.zoom = Math.min(4, state.zoom * 1.2); $("#zoom-ind").textContent = Math.round(state.zoom * 100) + "%"; applyZoom(); });
  $("#btn-zoom-out").addEventListener("click", () => { state.zoom = Math.max(0.2, state.zoom / 1.2); $("#zoom-ind").textContent = Math.round(state.zoom * 100) + "%"; applyZoom(); });
  $("#btn-zoom-reset").addEventListener("click", fitPage);
  $("#btn-run-ocr").addEventListener("click", () => runOcr(null));

  // search
  $("#btn-find").addEventListener("click", () => runFind().catch(showError));
  $("#btn-replace-preview").addEventListener("click", () => runReplace(false).catch(showError));
  $("#btn-replace-all").addEventListener("click", () => runReplace(true).catch(showError));

  // marks
  $$("#mark-colors .swatch").forEach((b) => b.addEventListener("click", () => {
    state.markColor = b.dataset.color;
    $$("#mark-colors .swatch").forEach((x) => x.classList.toggle("active", x === b));
  }));
  $$("#tab-marks [data-tool]").forEach((b) => b.addEventListener("click", () => {
    state.markTool = b.dataset.tool;
    $$("#tab-marks [data-tool]").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    toast("Tool armed — drag (or click for notes) on the page", "ok");
  }));
  $("#btn-search-highlight").addEventListener("click", () => highlightAllFound().catch(showError));

  // pages actions
  $$("#page-actions [data-act]").forEach((b) => b.addEventListener("click", () => {
    const act = b.dataset.act;
    if (act === "rotate") pagesAction("rotate", { delta: parseInt(b.dataset.delta, 10) });
    else if (act === "insert_blank") pagesAction("insert_blank", {});
    else pagesAction(act);
  }));
  $$("#tab-tools [data-act]").forEach((b) => b.addEventListener("click", () => {
    const act = b.dataset.act;
    if (act === "move_up" || act === "move_down") {
      const pnos = selectedPnos(); if (!pnos) { toast("Select a page first", "warn"); return; }
      const p = pnos[0];
      const order = state.pageList.map((x) => x.index);
      const i = order.indexOf(p);
      const j = act === "move_up" ? Math.max(0, i - 1) : Math.min(order.length - 1, i + 1);
      order.splice(i, 1); order.splice(j, 0, p);
      pagesAction("reorder", { order });
    } else pagesAction(act);
  }));

  // fields
  $("#btn-fields-save").addEventListener("click", () => saveFields().catch(showError));

  // tools
  $("#btn-optimize").addEventListener("click", () => runOptimize().catch(showError));
  $("#merge-files").addEventListener("change", (e) => mergeInto(e.target.files).catch(showError));

  // security
  $("#btn-encrypt").addEventListener("click", () => securityAction("encrypt", { password: $("#enc-user").value, owner_pw: $("#enc-owner").value }).catch(showError));
  $("#btn-decrypt").addEventListener("click", () => securityAction("decrypt", { password: $("#dec-pw").value }).catch(showError));
  $("#btn-sanitize").addEventListener("click", () => securityAction("sanitize", {
    remove_javascript: $("#sn-js").checked, clear_metadata: $("#sn-meta").checked,
    remove_embedded: $("#sn-emb").checked, remove_links: $("#sn-links").checked,
  }).catch(showError));
  $("#btn-metadata").addEventListener("click", () => securityAction("metadata", { metadata: { title: $("#md-title").value, author: $("#md-author").value } }).catch(showError));

  // batch
  $("#btn-batch").addEventListener("click", () => runBatch($("#batch-files").files).catch(showError));

  // panel text/scan
  $$("#text-mode button").forEach((b) => b.addEventListener("click", () => {
    $$("#text-mode button").forEach((x) => x.classList.toggle("active", x === b));
    if (editSel) editSel.kind = b.dataset.mode;
    if (b.dataset.mode === "line" && editSel) $("#text-input").value = $("#text-input").value;
  }));
  $("#btn-text-apply").addEventListener("click", () => applyTextEdit().catch(showError));
  $("#btn-text-cancel").addEventListener("click", () => {
    $("#panel-text").classList.add("hidden"); $("#panel-empty").classList.remove("hidden"); editSel = null;
  });
  $("#btn-scan-apply").addEventListener("click", () => applyScan().catch(showError));
  $("#btn-scan-ocr").addEventListener("click", () => ocrBox().catch(showError));
  $("#btn-scan-cancel").addEventListener("click", () => {
    state.sel = null; drawOverlay();
    $("#panel-scan").classList.add("hidden"); $("#panel-empty").classList.remove("hidden");
  });

  // raccourcis annoncés par le HTML (undo/redo)
  window.addEventListener("keydown", (e) => {
    if (!state.sid) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); undoRedo("undo"); }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") { e.preventDefault(); undoRedo("redo"); }
  });
  window.addEventListener("resize", () => { if (state.sid) fitPage(); });
}

function closeDocSilently() {
  if (state.sid) api(`/api/sessions/${state.sid}/close`, { method: "POST", json: {} }).catch(() => {});
  Object.assign(state, { sid: null, csrf: "", name: "", pages: 0 });
  setDocUI(false);
}

async function init() {
  bindUI();
  try {
    const { data } = await api("/api/health");
    const caps = data.capabilities || {};
    const banner = $("#banner");
    const msgs = [];
    if (caps.ocr && !caps.ocr.available) msgs.push("OCR not available — " + ((caps.ocr.tesseract || {}).hint || "install tesseract"));
    const lim = caps.limits || {};
    if (lim.max_upload_mb) msgs.push(`max upload ${lim.max_upload_mb} MB`);
    if (msgs.length) { banner.textContent = msgs.join(" · "); banner.classList.remove("hidden"); }
    $("#welcome-status").textContent = caps.ocr && caps.ocr.available
      ? `OCR ready (${(caps.ocr.engines || []).map((e) => e.name).join(", ")})`
      : "";
  } catch (e) { /* serveur pas prêt */ }
  setDocUI(false);
  setUndoUI();
}

document.addEventListener("DOMContentLoaded", init);
