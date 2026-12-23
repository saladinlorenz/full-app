(() => {
  "use strict";

  const KEY_CONV = "localchat.conversations.v1";
  const KEY_UI = "localchat.ui.v1";
  const KEY_OPTS = "localchat.modelopts.v1";
  const KEY_PIN = "localchat.pin";
  const KEY_PIN_SESSION = "localchat.pin.session";
  const MAX_ATTACHMENTS = 6;
  const MAX_TEXT_FILE = 150 * 1024;
  const TEXT_EXT = /\.(txt|md|markdown|json|jsonl|csv|tsv|log|py|js|mjs|ts|tsx|jsx|html|htm|css|xml|yaml|yml|ini|cfg|conf|toml|bat|ps1|sh|sql|env)$/i;

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));

  const clamp = (n, min, max, fallback) => {
    const v = Number(n);
    if (!Number.isFinite(v)) return fallback;
    return Math.min(max, Math.max(min, v));
  };

  const numOr = (value, fallback) => {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  };

  const uid = () => (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "").slice(0, 16) : Math.random().toString(36).slice(2) + Date.now().toString(36));

  const fmtBytes = (bytes) => {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} o`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} Ko`;
    if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(n < 10 * 1024 ** 2 ? 1 : 0)} Mo`;
    return `${(n / 1024 ** 3).toFixed(1)} Go`;
  };

  const fmtTime = (ts) => {
    try { return new Date(ts || Date.now()).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }); }
    catch { return ""; }
  };

  const fmtDate = (ts) => {
    try {
      const d = new Date(ts);
      const today = new Date();
      const start = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
      if (d.getTime() >= start) return `Aujourd'hui ${fmtTime(ts)}`;
      if (d.getTime() >= start - 86400000) return `Hier ${fmtTime(ts)}`;
      return d.toLocaleDateString("fr-FR", { day: "2-digit", month: "short" });
    } catch { return ""; }
  };

  const fmtNum = (n) => Number(n || 0).toLocaleString("fr-FR", { maximumFractionDigits: 1 });

  const estimateTokens = (text) => Math.ceil((text || "").length / 3.7);

  const state = {
    info: null,
    models: [],
    projectors: [],
    config: {},
    status: null,
    stats: null,
    convos: [],
    currentId: null,
    ui: { theme: "auto", selectedModel: "", selectedProjector: "", panelTab: "files", webSearch: false },
    modelOptions: {},
    pin: "",
    system: null,
    attachments: [],
    files: [],
    folders: [],
    searchQuery: "",
    streaming: false,
    ensuring: false,
    controller: null,
    panelTab: "files",
    logsSince: 0,
    logLines: [],
    logsLoading: false,
    scrim: "",
    fileEditing: null,
    lastEngineError: "",
    lastAssistantRegen: null,
    agent: { running: false, controller: null, log: [], changes: [], lines: 0 },
    research: null,
    taskflow: null,
    pdf: { file: null, jobId: "", busy: false, poll: 0, text: "", stats: null },
    sync: { available: false, timer: 0, pushing: false, pushAgain: false, pushed: {} },
    palette: { index: 0, items: [] },
  };

  const modelBy = (name) => state.models.find((m) => m.name === name) || null;
  const selectedModel = () => modelBy(state.ui.selectedModel);
  const currentConvo = () => state.convos.find((c) => c.id === state.currentId) || null;

  function pinHeaders() {
    return state.pin ? { "X-PIN": state.pin } : {};
  }

  async function readError(res) {
    let text = "";
    try { text = await res.text(); } catch { /* ignore */ }
    try {
      const data = JSON.parse(text);
      if (typeof data.detail === "string") return data.detail;
      if (Array.isArray(data.detail)) return data.detail.map((d) => d.msg || JSON.stringify(d)).join(", ");
      if (typeof data.error === "string") return data.error;
      if (data.error && typeof data.error.message === "string") return data.error.message;
    } catch { /* not json */ }
    return (text || `Erreur ${res.status}`).slice(0, 600);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {}, pinHeaders());
    let body = opts.body;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.json);
    }
    const res = await fetch(path, { method: opts.method || "GET", headers, body, signal: opts.signal });
    if (!res.ok) {
      const message = await readError(res);
      const error = new Error(message);
      error.status = res.status;
      if (res.status === 401) showPinModal();
      throw error;
    }
    if (opts.raw) return res;
    const type = res.headers.get("content-type") || "";
    if (type.includes("application/json")) {
      try { return await res.json(); } catch { return null; }
    }
    return res.text();
  }

  /* ---------------- persistence ---------------- */

  function normalizeMessage(message) {
    if (!message || (message.role !== "user" && message.role !== "assistant")) return null;
    return {
      id: String(message.id || uid()),
      role: message.role,
      content: String(message.content || ""),
      reasoning: String(message.reasoning || ""),
      images: Array.isArray(message.images) ? message.images.filter((u) => typeof u === "string") : [],
      files: Array.isArray(message.files) ? message.files.filter((f) => f && f.name).map((f) => ({
        name: String(f.name), kind: String(f.kind || "text"), content: String(f.content || ""), path: String(f.path || ""),
      })) : [],
      sources: Array.isArray(message.sources) ? message.sources.filter((s) => {
        if (!s || typeof s !== "object") return false;
        try {
          const url = new URL(String(s.url || ""));
          return url.protocol === "http:" || url.protocol === "https:";
        } catch { return false; }
      }).map((s) => ({
        title: String(s.title || ""),
        url: String(s.url || ""),
        domain: String(s.domain || ""),
        snippet: String(s.snippet || ""),
        provider: String(s.provider || ""),
      })) : [],
      web: message.web && typeof message.web === "object" ? {
        query: String(message.web.query || ""),
        provider: String(message.web.provider || ""),
        relay: String(message.web.relay || ""),
        errors: Array.isArray(message.web.errors) ? message.web.errors.map(String) : [],
      } : null,
      meta: message.meta && typeof message.meta === "object" ? message.meta : {},
      ts: message.ts || Date.now(),
      stopped: !!message.stopped,
      error: !!message.error,
    };
  }

  function normalizeConvo(convo) {
    if (!convo || convo.id == null) return null;
    const source = convo.payload && typeof convo.payload === "object"
      ? Object.assign({}, convo, convo.payload)
      : convo;
    let messages = source.messages;
    if (typeof messages === "string") {
      try { messages = JSON.parse(messages); } catch { messages = []; }
    }
    if (!Array.isArray(messages)) messages = [];
    const createdAt = Number(source.createdAt ?? source.created ?? source.created_at) || Date.now();
    return {
      id: String(source.id ?? convo.id),
      title: String(source.title || ""),
      createdAt,
      updatedAt: Number(source.updatedAt ?? source.updated ?? source.updated_at) || createdAt,
      model: String(source.model || ""),
      messages: messages.map(normalizeMessage).filter(Boolean),
    };
  }

  function normalizeConvos(list) {
    if (!Array.isArray(list)) return [];
    return list.map(normalizeConvo).filter(Boolean);
  }

  function loadConvos() {
    try {
      const raw = JSON.parse(localStorage.getItem(KEY_CONV) || "[]");
      if (!Array.isArray(raw)) return [];
      return normalizeConvos(raw);
    } catch { return []; }
  }

  function loadJSON(key, fallback) {
    try {
      const value = JSON.parse(localStorage.getItem(key) || "null");
      return value && typeof value === "object" ? value : fallback;
    } catch { return fallback; }
  }

  let saveTimer = 0;
  function saveConvos(immediate = false) {
    clearTimeout(saveTimer);
    const run = () => {
      let payload = JSON.stringify(state.convos);
      try {
        localStorage.setItem(KEY_CONV, payload);
      } catch {
        shrinkStorage();
        try {
          localStorage.setItem(KEY_CONV, JSON.stringify(state.convos));
          toast("Stockage local presque plein : les anciennes images ont été retirées.", "warn", 6000);
        } catch {
          toast("Impossible d'enregistrer la conversation : stockage local plein.", "error", 7000);
        }
      }
    };
    if (immediate) run(); else saveTimer = setTimeout(run, 250);
    scheduleServerSync();
  }

  function convoPayload(convo) {
    return JSON.stringify({
      id: convo.id, title: convo.title, createdAt: convo.createdAt, updatedAt: convo.updatedAt,
      model: convo.model, messages: convo.messages,
    });
  }

  function markConvoSynced(convo) {
    state.sync.pushed[convo.id] = convoPayload(convo);
  }

  function scheduleServerSync() {
    if (!state.sync.available) return;
    clearTimeout(state.sync.timer);
    state.sync.timer = setTimeout(() => { flushServerSync(); }, 700);
  }

  async function flushServerSync() {
    if (!state.sync.available) return;
    if (state.sync.pushing) {
      state.sync.pushAgain = true;
      return;
    }
    state.sync.pushing = true;
    try {
      const pending = state.convos.filter((convo) => state.sync.pushed[convo.id] !== convoPayload(convo));
      for (const convo of pending) {
        if (!state.convos.some((item) => item.id === convo.id)) continue;
        try {
          const payload = {
            id: convo.id, title: convo.title, createdAt: convo.createdAt, updatedAt: convo.updatedAt,
            model: convo.model, messages: convo.messages,
          };
          const serialized = JSON.stringify(payload);
          await api(`/api/conversations/${encodeURIComponent(convo.id)}`, { method: "PUT", json: payload });
          state.sync.pushed[convo.id] = serialized;
        } catch (error) {
          if (error.status === 401) return;
          if (!error.status || error.status === 404 || error.status === 405 || error.status === 501) {
            state.sync.available = false;
          }
          return;
        }
      }
    } finally {
      state.sync.pushing = false;
      if (state.sync.pushAgain) {
        state.sync.pushAgain = false;
        scheduleServerSync();
      }
    }
  }

  async function syncServerConversations() {
    try {
      const data = await api("/api/conversations");
      const serverList = normalizeConvos(Array.isArray(data) ? data : (data?.conversations || data?.items || data?.data || []));
      state.sync.available = true;
      const byId = new Map(state.convos.map((convo) => [convo.id, convo]));
      const serverIds = new Set();
      const needsUpload = new Set();
      for (const serverConvo of serverList) {
        serverIds.add(serverConvo.id);
        const local = byId.get(serverConvo.id);
        if (!local) {
          byId.set(serverConvo.id, serverConvo);
        } else if (serverConvo.updatedAt > local.updatedAt) {
          byId.set(serverConvo.id, serverConvo);
        } else if (local.updatedAt > serverConvo.updatedAt) {
          needsUpload.add(local.id);
        }
      }
      for (const local of state.convos) if (!serverIds.has(local.id)) needsUpload.add(local.id);

      state.convos = Array.from(byId.values());
      state.sync.pushed = {};
      for (const convo of state.convos) {
        if (!needsUpload.has(convo.id)) markConvoSynced(convo);
      }

      if (!state.convos.some((convo) => convo.id === state.currentId)) {
        state.currentId = state.convos[0]?.id || null;
        state.ui.currentId = state.currentId;
        saveUi();
      }

      saveConvos();
      renderConversations();
      if (state.currentId && !state.streaming) renderConversation(false);
    } catch {
      state.sync.available = false;
    }
  }

  async function deleteServerConversation(id) {
    if (!state.sync.available) return;
    try {
      await api(`/api/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
      delete state.sync.pushed[id];
    } catch (error) {
      if (!error.status || error.status === 404 || error.status === 405 || error.status === 501) {
        state.sync.available = false;
      }
    }
  }

  async function importServerConversations(convos) {
    if (!state.sync.available || !convos.length) return;
    try {
      await api("/api/conversations/import", { method: "POST", json: { conversations: convos } });
      convos.forEach(markConvoSynced);
    } catch (error) {
      if (!error.status || error.status === 404 || error.status === 405 || error.status === 501) {
        state.sync.available = false;
      }
    }
  }

  function shrinkStorage() {
    const sorted = [...state.convos].sort((a, b) => (a.id === state.currentId ? 1 : b.id === state.currentId ? -1 : b.updatedAt - a.updatedAt));
    for (const convo of sorted) {
      for (const msg of convo.messages) {
        if (msg.images && msg.images.length) msg.images = [];
        for (const f of msg.files || []) if (f.content) f.content = "";
        if (JSON.stringify(state.convos).length < 4.2 * 1024 * 1024) return;
      }
    }
  }

  let uiTimer = 0;
  function saveUi() {
    clearTimeout(uiTimer);
    uiTimer = setTimeout(() => {
      try { localStorage.setItem(KEY_UI, JSON.stringify(state.ui)); } catch { /* ignore */ }
    }, 150);
  }

  function saveModelOptions() {
    try { localStorage.setItem(KEY_OPTS, JSON.stringify(state.modelOptions)); } catch { /* ignore */ }
  }

  function storedPin() {
    return localStorage.getItem(KEY_PIN) || sessionStorage.getItem(KEY_PIN_SESSION) || "";
  }

  function rememberPin(pin, remember) {
    localStorage.removeItem(KEY_PIN);
    sessionStorage.removeItem(KEY_PIN_SESSION);
    if (!pin) return;
    if (remember) localStorage.setItem(KEY_PIN, pin);
    else sessionStorage.setItem(KEY_PIN_SESSION, pin);
  }

  /* ---------------- markdown ---------------- */

  function renderMarkdown(source) {
    if (!source) return "";
    let text = String(source).replace(/\r\n?/g, "\n");
    const codeBlocks = [];
    const codeSpans = [];
    const linkTokens = [];

    text = text.replace(/```([^\n`]*)\n([\s\S]*?)```/g, (_m, lang, code) => {
      codeBlocks.push({ lang: (lang || "text").trim(), code });
      return `\n\u0000B${codeBlocks.length - 1}\u0000\n`;
    });
    text = text.replace(/```([^\n`]*)\n([\s\S]*)$/, (_m, lang, code) => {
      codeBlocks.push({ lang: (lang || "text").trim(), code });
      return `\n\u0000B${codeBlocks.length - 1}\u0000\n`;
    });

    text = text.replace(/`([^`\n]+)`/g, (_m, code) => {
      codeSpans.push(esc(code));
      return `\u0000I${codeSpans.length - 1}\u0000`;
    });

    text = text.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (_m, alt, url) => {
      const safe = safeUrl(url, true);
      if (!safe) return esc(alt);
      linkTokens.push(`<img src="${esc(safe)}" alt="${esc(alt)}" loading="lazy">`);
      return `\u0000L${linkTokens.length - 1}\u0000`;
    });
    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, url) => {
      const safe = safeUrl(url, false);
      if (!safe) return esc(label);
      linkTokens.push(`<a href="${esc(safe)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`);
      return `\u0000L${linkTokens.length - 1}\u0000`;
    });

    text = esc(text);

    const inline = (input) => {
      let s = input;
      s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
      s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
      s = s.replace(/(^|[\s(])\*([^*\n]+)\*/g, "$1<em>$2</em>");
      s = s.replace(/(^|[\s(])_([^_\n]+)_/g, "$1<em>$2</em>");
      s = s.replace(/https?:\/\/[^\s<>\u0000]+/g, (url) => {
        const clean = url.replace(/[.,;:!?]+$/, "");
        const tail = url.slice(clean.length);
        return `<a href="${esc(clean)}" target="_blank" rel="noopener noreferrer">${clean}</a>${tail}`;
      });
      s = s.replace(/\u0000I(\d+)\u0000/g, (_m, i) => `<code>${codeSpans[Number(i)] || ""}</code>`);
      s = s.replace(/\u0000L(\d+)\u0000/g, (_m, i) => linkTokens[Number(i)] || "");
      return s;
    };

    const isTableStart = (lines, i) => {
      if (!lines[i] || !lines[i].includes("|")) return false;
      const next = lines[i + 1] || "";
      return /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(next);
    };

    const splitRow = (line) => line.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((cell) => cell.trim());

    const parseTable = (lines, start) => {
      const header = splitRow(lines[start]);
      const aligns = splitRow(lines[start + 1]).map((cell) => {
        const left = cell.startsWith(":");
        const right = cell.endsWith(":");
        if (left && right) return "center";
        if (right) return "right";
        if (left) return "left";
        return "";
      });
      let i = start + 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        rows.push(splitRow(lines[i]));
        i += 1;
      }
      const cell = (tag, content, index) => `<${tag}${aligns[index] ? ` style="text-align:${aligns[index]}"` : ""}>${inline(content)}</${tag}>`;
      let html = "<table><thead><tr>" + header.map((h, idx) => cell("th", h, idx)).join("") + "</tr></thead><tbody>";
      for (const row of rows) html += "<tr>" + header.map((_h, idx) => cell("td", row[idx] || "", idx)).join("") + "</tr>";
      return { html: html + "</tbody></table>", next: i };
    };

    const parseList = (lines, start) => {
      const ordered = /^\s*\d+[.)]\s+/.test(lines[start]);
      const items = [];
      let i = start;
      while (i < lines.length) {
        const match = lines[i].match(/^\s*(?:[-*+]|\d+[.)])\s+(.*)$/);
        if (match) {
          items.push(match[1]);
          i += 1;
          while (i < lines.length && lines[i].trim() && !/^\s*(?:[-*+]|\d+[.)])\s+/.test(lines[i]) && !/^\u0000B\d+\u0000$/.test(lines[i]) && !/^#{1,6}\s/.test(lines[i])) {
            items[items.length - 1] += " " + lines[i].trim();
            i += 1;
          }
          continue;
        }
        if (!lines[i].trim()) {
          let j = i + 1;
          while (j < lines.length && !lines[j].trim()) j += 1;
          if (j < lines.length && /^\s*(?:[-*+]|\d+[.)])\s+/.test(lines[j])) { i = j; continue; }
        }
        break;
      }
      const tag = ordered ? "ol" : "ul";
      return { html: `<${tag}>` + items.map((item) => `<li>${inline(item)}</li>`).join("") + `</${tag}>`, next: i };
    };

    const blockify = (input) => {
      const lines = input.split("\n");
      let html = "";
      let i = 0;
      while (i < lines.length) {
        const line = lines[i];
        if (!line.trim()) { i += 1; continue; }
        const block = line.match(/^\u0000B(\d+)\u0000$/);
        if (block) {
          const item = codeBlocks[Number(block[1])];
          if (item) {
            html += `<div class="codeBlock"><div class="codeHead"><span class="lang">${esc(item.lang)}</span><button class="codeCopy" type="button">Copier</button></div><pre><code>${esc(item.code.replace(/\n$/, ""))}</code></pre></div>`;
          }
          i += 1;
          continue;
        }
        if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { html += "<hr>"; i += 1; continue; }
        const heading = line.match(/^(#{1,6})\s+(.+?)\s*#*$/);
        if (heading) {
          const level = heading[1].length;
          html += `<h${level}>${inline(heading[2])}</h${level}>`;
          i += 1;
          continue;
        }
        if (/^\s*>/.test(line)) {
          const parts = [];
          while (i < lines.length && (/^\s*>/.test(lines[i]) || (!lines[i].trim() && i + 1 < lines.length && /^\s*>/.test(lines[i + 1])))) {
            parts.push(lines[i].replace(/^\s*>\s?/, ""));
            i += 1;
          }
          html += `<blockquote>${blockify(parts.join("\n"))}</blockquote>`;
          continue;
        }
        if (/^\s*(?:[-*+]|\d+[.)])\s+/.test(line)) {
          const result = parseList(lines, i);
          html += result.html;
          i = result.next;
          continue;
        }
        if (isTableStart(lines, i)) {
          const result = parseTable(lines, i);
          html += result.html;
          i = result.next;
          continue;
        }
        const paragraph = [];
        while (i < lines.length) {
          const current = lines[i];
          if (!current.trim()) break;
          if (/^\s*(?:[-*+]|\d+[.)])\s+/.test(current) || /^#{1,6}\s/.test(current) || /^\s*>/.test(current) || /^\u0000B\d+\u0000$/.test(current) || isTableStart(lines, i)) break;
          paragraph.push(current);
          i += 1;
        }
        if (paragraph.length) html += `<p>${paragraph.map(inline).join("<br>")}</p>`;
        else i += 1;
      }
      return html;
    };

    return blockify(text);
  }

  function safeUrl(url, image) {
    const value = String(url || "").trim();
    if (image && /^data:image\/(png|jpe?g|webp|gif);base64,/i.test(value)) return value;
    try {
      const parsed = new URL(value, location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:" || parsed.protocol === "mailto:") return parsed.href;
    } catch { /* ignore */ }
    return "";
  }

  /* ---------------- themes / UI basics ---------------- */

  function actualTheme() {
    if (state.ui.theme === "auto") {
      return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
    }
    return state.ui.theme;
  }

  function applyTheme() {
    const theme = actualTheme();
    document.documentElement.dataset.theme = theme;
    const meta = $('meta[name="theme-color"]');
    if (meta) meta.content = theme === "dark" ? "#080c13" : "#f5f7fb";
    $$("#themeSeg button").forEach((b) => b.classList.toggle("active", b.dataset.themeChoice === state.ui.theme));
  }

  function toast(message, kind = "info", duration = 4200) {
    const wrap = $("#toasts");
    if (!wrap) return;
    const icon = kind === "error" ? "alert" : kind === "ok" ? "check" : kind === "warn" ? "alert" : "spark";
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.innerHTML = `<svg><use href="#i-${icon}"/></svg><span></span><button aria-label="Fermer"><svg><use href="#i-x"/></svg></button>`;
    node.querySelector("span").textContent = message;
    const remove = () => { node.style.opacity = "0"; setTimeout(() => node.remove(), 160); };
    node.querySelector("button").addEventListener("click", remove);
    wrap.appendChild(node);
    if (duration) setTimeout(remove, duration);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      try {
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
        return true;
      } catch { return false; }
    }
  }

  function downloadBlob(filename, content, type = "text/plain;charset=utf-8") {
    const blob = content instanceof Blob ? content : new Blob([content], { type });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }

  function jsonError(error) {
    toast(error.message || "Une erreur est survenue.", "error", 7000);
  }

  /* ---------------- boot ---------------- */

  async function boot() {
    state.ui = Object.assign(state.ui, loadJSON(KEY_UI, {}));
    if (!["auto", "dark", "light"].includes(state.ui.theme)) state.ui.theme = "auto";
    state.modelOptions = loadJSON(KEY_OPTS, {});
    state.convos = loadConvos();
    state.pin = storedPin();
    state.currentId = state.ui.currentId && state.convos.some((c) => c.id === state.ui.currentId)
      ? state.ui.currentId
      : (state.convos[0]?.id || null);

    bindEvents();
    applyTheme();
    autosize();

    try {
      await refreshInfo();
    } catch (error) {
      toast(error.message, "error", 8000);
    }

    const authed = await checkAuth();
    if (authed) {
      syncServerConversations();
      loadSystemInfo();
      await refreshStatus();
      if (state.status?.ready && state.status.active?.model && state.status.active.model !== state.ui.selectedModel) {
        selectModel(state.status.active.model);
      }
      loadFiles();
    }
    renderAll();
    if (state.currentId) renderConversation();
    else showWelcome();

    startPolling();
    registerServiceWorker();

    // Lien profond pour le portail unifié : #pane=agent ouvre la console
    // agent (aider) directement ; mêmes valeurs que les onglets du panneau.
    const pane = (location.hash.match(/^#pane=([a-z]+)$/) || [])[1];
    if (pane && ["files", "pdf", "agent", "logs", "settings", "api", "about"].includes(pane)) {
      openPanel(pane);
    }
  }

  async function refreshInfo() {
    const info = await api("/api/info");
    state.info = info;
    state.models = info.models || [];
    state.projectors = info.projectors || [];
    state.config = Object.assign({}, info.config || {});

    const names = state.models.map((m) => m.name);
    if (!names.includes(state.ui.selectedModel)) {
      const fallback = info.config?.default_model;
      state.ui.selectedModel = names.includes(fallback) ? fallback : (names[0] || "");
    }
    if (state.ui.selectedProjector && !state.projectors.includes(state.ui.selectedProjector)) {
      state.ui.selectedProjector = "";
    }
    if (!state.ui.selectedProjector) {
      state.ui.selectedProjector = optionsFor(state.ui.selectedModel).mmproj || "";
    }
    saveUi();
  }

  async function checkAuth() {
    if (!state.info?.pin_required) return true;
    if (!state.pin) {
      showPinModal();
      return false;
    }
    try {
      await api("/api/auth", { method: "POST", json: { pin: state.pin } });
      return true;
    } catch (error) {
      if (error.status === 401 || error.status === 429) {
        state.pin = "";
        rememberPin("", false);
        showPinModal(error.message);
      }
      return false;
    }
  }

  async function refreshStatus() {
    try {
      state.status = await api("/api/status");
      if (state.status?.error && state.status.error !== state.lastEngineError) {
        state.lastEngineError = state.status.error;
        toast(state.status.error, "error", 8000);
      }
      if (!state.status?.error) state.lastEngineError = "";
    } catch { /* handled by api */ }
    updateEngineUI();
  }

  function startPolling() {
    let ticks = 0;
    setInterval(async () => {
      if (document.hidden || !$("#pinModal").hidden) return;
      await refreshStatus();
      // La liste des modèles change quand on dépose un .gguf : rafraîchie
      // périodiquement (optimisation étape 4 : 16 ticks ≈ 67 s au lieu de ~34 s).
      if (++ticks % 16 === 0) {
        try {
          const before = state.models.map((m) => m.name).join("|");
          await refreshInfo();
          const after = state.models.map((m) => m.name).join("|");
          if (after !== before) {
            renderModelMenu();
            const setModel = $("#setModel");
            if (setModel) {
              const keep = setModel.value;
              setModel.innerHTML = state.models.map((m) => `<option value="${esc(m.name)}">${esc(m.label)} · ${m.mb} Mo</option>`).join("");
              if ([...setModel.options].some((o) => o.value === keep)) setModel.value = keep;
            }
            toast(`Modèles mis à jour : ${state.models.length} modèle(s) dans le dossier.`, "ok", 3500);
          }
        } catch (err) {
          //Erreur transitoire : on retentera au tour suivant.
        }
      }
      if (!$("#panel").hidden) {
        // Optimisation étape 4 : logs toutes les 2 secondes de tick, stats toutes les 3,
        // au lieu de chaque tick (le contenu incrémental via ?since= est conservé).
        if (state.panelTab === "logs" && ticks % 2 === 0) loadLogs(false);
        if (state.panelTab === "about" && ticks % 3 === 0) loadStats();
      }
    }, 4200);
  }

  function renderAll() {
    renderTopbar();
    renderModelMenu();
    renderConversations();
    renderWelcome();
    syncSettingsForm();
    renderAttachments();
    updateInfoBits();
    updateEngineUI();
    updateComposerState();
  }

  async function loadSystemInfo() {
    try {
      const data = await api("/api/system");
      state.system = data?.system ? Object.assign({}, data, data.system) : (data || null);
    } catch {
      state.system = fallbackSystemInfo();
    }
    renderHardwareInfo();
  }

  function fallbackSystemInfo() {
    const info = state.info;
    if (!info) return null;
    return {
      cpu: info.cpu_model || info.processor || info.platform || "",
      threads: info.cpu_count,
      ram_total_gb: info.ram_total_gb,
      ram_available_gb: info.ram_available_gb,
      gpu: "",
      recommended: [],
    };
  }

  function systemNumber(system, keys) {
    for (const key of keys) {
      const value = Number(system?.[key]);
      if (Number.isFinite(value) && value > 0) return value;
    }
    return null;
  }

  function cpuInfo(system) {
    const cpu = system?.cpu;
    const label = typeof cpu === "string"
      ? cpu
      : (cpu?.model || cpu?.name || system?.cpu_model || system?.processor || system?.platform || "—");
    const cores = systemNumber(system, ["cores", "cpu_cores", "physical_cores"]) ?? systemNumber(cpu, ["cores", "physical_cores"]);
    const threads = systemNumber(system, ["threads", "cpu_threads", "cpu_count", "logical_cores"]) ?? systemNumber(cpu, ["threads", "logical_cores"]);
    return { label, cores, threads };
  }

  function ramInfo(system) {
    const ram = system?.ram || {};
    const total = systemNumber(system, ["ram_total_gb", "total_ram_gb", "memory_total_gb"])
      ?? systemNumber(ram, ["total_gb", "total"]);
    const available = systemNumber(system, ["ram_available_gb", "available_ram_gb", "memory_available_gb"])
      ?? systemNumber(ram, ["available_gb", "available"]);
    return { total, available };
  }

  function gpuLabel(system) {
    const gpu = system?.gpu || system?.gpus;
    if (!gpu) return "—";
    if (typeof gpu === "string") return gpu;
    if (Array.isArray(gpu)) {
      const labels = gpu.map((item) => (typeof item === "string" ? item : (item?.name || item?.model || ""))).filter(Boolean);
      return labels.length ? labels.join(", ") : "—";
    }
    return gpu.name || gpu.model || "—";
  }

  function renderHardwareInfo() {
    const system = state.system;
    const summary = $("#hardwareSummary");
    if (summary) {
      if (!system) {
        summary.innerHTML = `<div class="emptyState">Informations matérielles indisponibles.</div>`;
      } else {
        const cpu = cpuInfo(system);
        const ram = ramInfo(system);
        const cores = cpu.cores != null ? `${fmtNum(cpu.cores)} cœurs` : "";
        const threads = cpu.threads != null ? `${fmtNum(cpu.threads)} threads` : "";
        summary.innerHTML = `
          <div class="hwRow"><small>Processeur</small><strong>${esc(cpu.label)}</strong></div>
          <div class="hwRow"><small>Cœurs / threads</small><strong>${esc([cores, threads].filter(Boolean).join(" · ") || "—")}</strong></div>
          <div class="hwRow"><small>RAM totale</small><strong>${ram.total != null ? `${fmtNum(ram.total)} Go` : "—"}</strong></div>
          <div class="hwRow"><small>RAM disponible</small><strong>${ram.available != null ? `${fmtNum(ram.available)} Go` : "—"}</strong></div>
          <div class="hwRow"><small>GPU</small><strong>${esc(gpuLabel(system))}</strong></div>`;
      }
    }

    const recommendation = $("#modelRecommendation");
    if (recommendation) {
      let recommended = system?.recommended;
      if (!Array.isArray(recommended)) {
        recommended = recommended && typeof recommended === "object"
          ? Object.entries(recommended).map(([name, value]) => (
            typeof value === "string" ? { name, reason: value } : Object.assign({ name }, value || {})
          ))
          : [];
      }
      const items = recommended.slice(0, 3).map((item) => {
        if (typeof item === "string") return { name: item, reason: "" };
        return {
          name: String(item?.name || item?.label || item?.model || "Modèle recommandé"),
          reason: String(item?.reason || item?.why || item?.note || item?.description || ""),
        };
      });
      recommendation.hidden = !items.length;
      recommendation.innerHTML = items.length
        ? items.map((item) => `<div class="recItem"><strong>${esc(item.name)}</strong>${item.reason ? `<small>${esc(item.reason)}</small>` : ""}</div>`).join("")
        : "";
    }
  }

  function updateInfoBits() {
    if (!state.info) return;
    if ($("#appVersion")) $("#appVersion").textContent = state.info.version || "1.2.0";
    if ($("#wsPath")) $("#wsPath").textContent = state.info.workspace || "";
    const urls = state.info.lan_urls || [];
    const lanBox = $("#lanBox");
    if (lanBox) {
      lanBox.hidden = !urls.length;
      if (urls.length && $("#lanUrl")) $("#lanUrl").textContent = urls[0];
    }
  }

  /* ---------------- auth modal ---------------- */

  function showPinModal(message = "") {
    const modal = $("#pinModal");
    if (!modal) return;
    modal.hidden = false;
    const err = $("#pinError");
    err.hidden = !message;
    err.textContent = message;
    const input = $("#pinInput");
    input.value = "";
    setTimeout(() => input.focus(), 60);
  }

  function hidePinModal() {
    $("#pinModal").hidden = true;
  }

  async function submitPin(event) {
    event.preventDefault();
    const input = $("#pinInput");
    const errorEl = $("#pinError");
    const pin = input.value.trim();
    if (!pin) {
      errorEl.hidden = false;
      errorEl.textContent = "Saisis le PIN.";
      return;
    }
    try {
      await api("/api/auth", { method: "POST", json: { pin } });
      state.pin = pin;
      rememberPin(pin, $("#pinRemember").checked);
      hidePinModal();
      toast("Accès déverrouillé.", "ok");
      await refreshStatus();
      syncServerConversations();
      loadSystemInfo();
      renderAll();
      if (state.currentId) renderConversation();
      loadFiles();
    } catch (error) {
      errorEl.hidden = false;
      errorEl.textContent = error.message;
      input.select();
    }
  }

  /* ---------------- models ---------------- */

  function optionsFor(name) {
    const model = modelBy(name);
    const recommended = model?.recommended || { threads: 4, context: 4096, flash_attn: false, disable_thinking: false, mmproj: "" };
    const stored = state.modelOptions[name] || {};
    const merged = Object.assign({}, recommended, stored);
    merged.threads = clamp(merged.threads, 1, 64, recommended.threads);
    merged.context = clamp(merged.context, 512, 32768, recommended.context);
    merged.flash_attn = !!merged.flash_attn;
    merged.disable_thinking = !!merged.disable_thinking;
    if (!model?.vision) merged.mmproj = "";
    return merged;
  }

  function selectModel(name, persist = true) {
    if (!modelBy(name)) return;
    state.ui.selectedModel = name;
    const opts = optionsFor(name);
    state.ui.selectedProjector = opts.mmproj || "";
    if (persist) saveUi();
    renderTopbar();
    renderWelcome();
    renderModelMenu();
    syncSettingsForm();
    updateComposerState();
  }

  function renderTopbar() {
    updateEngineUI();
  }

  function updateEngineUI() {
    const st = state.status || {};
    const active = st.active || {};
    const selected = selectedModel();
    const activeModel = modelBy(active.model);
    const selectedLabel = selected?.label || "Choisir un modèle";
    const mode = st.loading ? "loading" : st.running ? (st.error ? "error" : "ready") : (st.error ? "error" : "");

    const topDot = $("#topDot");
    const sideDot = $("#sideDot");
    [topDot, sideDot].forEach((dot) => setDot(dot, mode));

    $("#topModel").textContent = selectedLabel;
    $("#sideModel").textContent = st.loading ? "Chargement…" : st.running ? (activeModel?.label || active.model || "Moteur actif") : "Moteur arrêté";

    if (st.loading) {
      $("#topMeta").textContent = "Chargement du modèle…";
      $("#sideMeta").textContent = "Merci de patienter";
    } else if (st.running) {
      const label = activeModel?.label || active.model || "Modèle";
      if (active.model === state.ui.selectedModel) {
        $("#topMeta").textContent = `Prêt · ${active.threads || "?"} threads · ${active.context || "?"} ctx`;
      } else {
        $("#topMeta").textContent = `Moteur : ${label}`;
      }
      const ram = st.ram_mb ? `${fmtNum(st.ram_mb)} Mo` : "—";
      const cpu = st.cpu != null ? `${fmtNum(st.cpu)} %` : "—";
      $("#sideMeta").textContent = `${ram} · ${cpu} CPU`;
    } else {
      $("#topMeta").textContent = selected ? `${selected.mb} Mo · ${selected.note}` : "Aucun modèle disponible";
      $("#sideMeta").textContent = st.error ? "Voir les journaux" : "Aucun modèle chargé";
    }

    const loadBtn = $("#loadBtn");
    if (loadBtn) {
      if (st.loading) {
        loadBtn.innerHTML = `<span class="spinner"></span><span>Chargement</span>`;
        loadBtn.disabled = true;
      } else if (st.running && active.model === state.ui.selectedModel) {
        loadBtn.innerHTML = `<svg><use href="#i-stop"/></svg><span>Décharger</span>`;
        loadBtn.disabled = state.streaming;
      } else {
        loadBtn.innerHTML = `<svg><use href="#i-power"/></svg><span>${st.running ? "Basculer" : "Charger"}</span>`;
        loadBtn.disabled = state.streaming || !selected;
      }
    }

    const hint = $("#engineHint");
    if (hint) {
      if (st.loading) { hint.textContent = "Chargement du moteur…"; hint.classList.add("busy"); }
      else if (st.running) { hint.textContent = `${active.threads || "?"} threads · ${fmtNum(st.ram_mb)} Mo`; hint.classList.remove("busy"); }
      else { hint.textContent = st.error ? "Erreur moteur" : "Moteur arrêté"; hint.classList.remove("busy"); }
    }

    $$(".modelCard").forEach((card) => {
      const name = card.dataset.model;
      const dot = card.querySelector(".statusDot");
      setDot(dot, name === active.model && st.running ? "ready" : "");
      card.classList.toggle("active", name === state.ui.selectedModel);
    });

    const agentModel = $("#agentModel");
    if (agentModel) {
      agentModel.textContent = st.running
        ? `Modèle : ${activeModel?.label || active.model || "local"}`
        : "Aucun moteur actif";
    }
    const agentHint = $("#agentHint");
    if (agentHint && !state.agent.running) {
      agentHint.textContent = st.running
        ? "Aider utilise le modèle actif. Sans Git, aucune annulation automatique."
        : "Charge un modèle avant de lancer Aider.";
    }

    if (!$("#modelMenu").hidden) renderModelMenu();
    updateCtxMeter();
    if (state.panelTab === "api" && !$("#panel").hidden) renderApiDocs();
  }

  function setDot(dot, mode) {
    if (!dot) return;
    dot.classList.remove("ready", "loading", "error");
    if (mode) dot.classList.add(mode);
  }

  function renderModelMenu() {
    const menu = $("#modelMenu");
    if (!menu) return;
    const st = state.status || {};
    const active = st.active || {};
    let html = state.models.map((model) => {
      const isActive = st.running && active.model === model.name;
      const tags = [
        model.vision ? '<span class="miniTag accent">Vision</span>' : "",
        model.reasoning ? '<span class="miniTag violet">Réflexion</span>' : "",
      ].filter(Boolean).join("");
      return `<button class="menuItem ${model.name === state.ui.selectedModel ? "selected" : ""}" data-model="${esc(model.name)}" role="option">
        <span class="statusDot ${isActive ? "ready" : ""}"></span>
        <span class="menuText"><strong>${esc(model.label)}</strong><small>${model.mb} Mo · ${esc(model.note)}</small></span>
        <span class="menuTags">${tags}${isActive ? '<span class="miniTag ok">Actif</span>' : ""}</span>
      </button>`;
    }).join("");
    if (!state.models.length) html = `<div class="menuEmpty">Aucun modèle .gguf trouvé.</div>`;
    if (st.running) {
      html += `<div class="menuSep"></div><button class="menuAction" data-menu-action="reload"><svg><use href="#i-refresh"/></svg>Recharger le modèle actif</button>`;
      html += `<button class="menuAction danger" data-menu-action="unload"><svg><use href="#i-stop"/></svg>Décharger le moteur</button>`;
    }
    menu.innerHTML = html;
  }

  async function loadModel(name, override = null) {
    const model = modelBy(name);
    if (!model) { toast("Choisis un modèle.", "warn"); return false; }
    if (state.streaming) { toast("Arrête la génération en cours.", "warn"); return false; }
    const opts = override || optionsFor(name);
    const mmproj = model.vision ? (opts.mmproj || state.ui.selectedProjector || "") : "";
    state.status = Object.assign({}, state.status || {}, { loading: true, running: false, ready: false });
    updateEngineUI();
    updateComposerState();
    try {
      const st = await api("/api/load", {
        method: "POST",
        json: {
          model: name,
          mmproj,
          threads: Number(opts.threads),
          context: Number(opts.context),
          flash_attn: !!opts.flash_attn,
          disable_thinking: !!opts.disable_thinking,
        },
      });
      state.status = st;
      state.lastEngineError = "";
      updateEngineUI();
      updateComposerState();
      renderConversations();
      toast(`${model.label} prêt en ${st.load_s ?? "?"} s.`, "ok", 3500);
      return true;
    } catch (error) {
      state.status = Object.assign({}, state.status || {}, { loading: false, running: false, ready: false, error: error.message });
      updateEngineUI();
      updateComposerState();
      jsonError(error);
      return false;
    }
  }

  async function unloadModel() {
    if (state.streaming) { toast("Arrête la génération en cours.", "warn"); return; }
    try {
      const st = await api("/api/unload", { method: "POST" });
      state.status = st;
      updateEngineUI();
      updateComposerState();
      toast("Moteur déchargé.", "ok");
    } catch (error) {
      jsonError(error);
    }
  }

  async function toggleLoad() {
    if (state.status?.loading) return;
    const activeModel = state.status?.active?.model;
    if (state.status?.running && activeModel === state.ui.selectedModel) await unloadModel();
    else await loadModel(state.ui.selectedModel);
  }

  async function ensureReady() {
    if (!state.ui.selectedModel) { toast("Choisis un modèle.", "warn"); return false; }
    if (state.status?.loading) { toast("Le moteur est en cours de chargement.", "warn"); return false; }
    // Un modèle tourne déjà : on le garde et on resynchronise la sélection
    // dessus, au lieu de recharger le modèle mémorisé (bug : Gemma se
    // rechargeait tout seul après un chargement manuel de Qwen).
    if (state.status?.ready && state.status.active?.model) {
      if (state.status.active.model !== state.ui.selectedModel) selectModel(state.status.active.model);
      return true;
    }
    state.ensuring = true;
    updateComposerState();
    try {
      return await loadModel(state.ui.selectedModel);
    } finally {
      state.ensuring = false;
      updateComposerState();
    }
  }

  /* ---------------- welcome ---------------- */

  function renderWelcome() {
    const wrap = $("#welcome");
    if (!wrap) return;
    const st = state.status || {};
    const active = st.active || {};
    const selected = state.ui.selectedModel;
    const cards = state.models.map((model) => {
      const loaded = st.running && active.model === model.name;
      return `<button class="modelCard ${model.name === selected ? "active" : ""}" data-model="${esc(model.name)}" title="Sélectionner ${esc(model.label)}">
        <div class="modelCardHead">
          <strong>${esc(model.label)}</strong>
          ${model.vision ? '<span class="miniTag accent">Vision</span>' : ""}
          <span class="statusDot ${loaded ? "ready" : ""}"></span>
        </div>
        <div class="modelCardSub">${esc(model.note)} · ${model.mb} Mo</div>
        <div class="modelCardFoot">
          <span class="miniTag">${optionsFor(model.name).threads} threads</span>
          <span class="miniTag">ctx ${optionsFor(model.name).context}</span>
          ${model.reasoning ? '<span class="miniTag violet">Réflexion</span>' : ""}
        </div>
      </button>`;
    }).join("");

    const empty = state.info?.model_error
      ? `<div class="emptyState">${esc(state.info.model_error)}</div>`
      : `<div class="emptyState">Aucun fichier .gguf dans le dossier de modèles.</div>`;

    wrap.innerHTML = `
      <div class="welcomeTop">
        <div class="orb"><svg><use href="#i-spark"/></svg></div>
        <h1>Votre IA, <em>en local</em>.</h1>
        <p class="welcomeSub">Un chat privé propulsé par llama.cpp. Rien ne quitte cet ordinateur sauf si tu actives la recherche web.</p>
        <div class="welcomeBadges">
          <span class="badge"><svg><use href="#i-shield"/></svg>Local par défaut</span>
          <span class="badge"><svg><use href="#i-cpu"/></svg>CPU uniquement</span>
          <span class="badge violet"><svg><use href="#i-image"/></svg>Vision avec Gemma 4</span>
        </div>
      </div>
      <div class="welcomeSection">
        <div class="welcomeLabel"><span>Choisir un modèle</span></div>
        <div class="modelGrid">${cards || empty}</div>
      </div>
      <div class="welcomeSection">
        <div class="welcomeLabel"><span>Pour commencer</span></div>
        <div class="promptGrid">
          <button class="promptCard" data-prompt="Résume ce texte en cinq points clés :"><svg><use href="#i-clip"/></svg><span>Résumer un document</span></button>
          <button class="promptCard violet" data-prompt="Explique-moi simplement comment fonctionne "><svg><use href="#i-spark"/></svg><span>Expliquer une idée</span></button>
          <button class="promptCard" data-prompt="Écris un e-mail professionnel pour "><svg><use href="#i-edit"/></svg><span>Rédiger un e-mail</span></button>
          <button class="promptCard warn" data-action="pick-image"><svg><use href="#i-image"/></svg><span>Analyser une image</span></button>
        </div>
      </div>`;
  }

  function showWelcome() {
    const welcome = $("#welcome");
    if (welcome) welcome.hidden = false;
    const messages = $("#messages");
    if (messages) messages.innerHTML = "";
  }

  /* ---------------- conversations ---------------- */

  function convoGroup(ts) {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    if (ts >= start) return "Aujourd'hui";
    if (ts >= start - 86400000) return "Hier";
    if (ts >= start - 7 * 86400000) return "7 derniers jours";
    return "Plus ancien";
  }

  function convoMatches(convo, query) {
    if (!query) return true;
    if (String(convo.title || "").toLowerCase().includes(query)) return true;
    return convo.messages.some((msg) =>
      String(msg.content || "").toLowerCase().includes(query) ||
      String(msg.reasoning || "").toLowerCase().includes(query) ||
      (msg.files || []).some((file) => String(file.name || "").toLowerCase().includes(query)));
  }

  function renderConversations() {
    const list = $("#convList");
    if (!list) return;
    const query = state.searchQuery.trim().toLowerCase();
    const convos = [...state.convos].sort((a, b) => b.updatedAt - a.updatedAt);
    const filtered = query ? convos.filter((convo) => convoMatches(convo, query)) : convos;
    $("#convCount").textContent = String(filtered.length);
    if (!filtered.length) {
      list.innerHTML = query
        ? `<div class="emptyState" style="border:0;padding:14px 8px">Aucune conversation ne correspond à « ${esc(state.searchQuery.trim())} ».<div style="margin-top:8px"><button class="btn btnGhost btnSmall" type="button" data-clear-search>Effacer la recherche</button></div></div>`
        : `<div class="emptyState" style="border:0;padding:14px 8px">Aucune conversation.</div>`;
      return;
    }
    let html = "";
    let lastGroup = "";
    for (const convo of filtered) {
      const group = convoGroup(convo.updatedAt);
      if (group !== lastGroup) {
        html += `<div class="convGroup">${group}</div>`;
        lastGroup = group;
      }
      const title = convo.title || "Nouvelle conversation";
      const count = convo.messages.filter((m) => m.role === "user").length;
      html += `<div class="convItem ${convo.id === state.currentId ? "active" : ""}" data-conv="${esc(convo.id)}" role="button" tabindex="0">
        <svg><use href="#i-chat"/></svg>
        <span class="convItemText"><strong>${esc(title)}</strong><small>${count ? `${count} message${count > 1 ? "s" : ""} · ` : ""}${fmtDate(convo.updatedAt)}</small></span>
        <span class="convActions">
          <button data-conv-action="rename" title="Renommer" aria-label="Renommer"><svg><use href="#i-edit"/></svg></button>
          <button class="del" data-conv-action="delete" title="Supprimer" aria-label="Supprimer"><svg><use href="#i-trash"/></svg></button>
        </span>
      </div>`;
    }
    list.innerHTML = html;
  }

  function renderConversation(forceScroll = true) {
    const convo = currentConvo();
    const welcome = $("#welcome");
    const messages = $("#messages");
    if (!convo) { showWelcome(); updateCtxMeter(); return; }
    if (convo.model && modelBy(convo.model) && convo.model !== state.ui.selectedModel) {
      selectModel(convo.model);
    }
    const stick = forceScroll || isNearBottom();
    welcome.hidden = convo.messages.length > 0;
    let html = "";
    convo.messages.forEach((msg, index) => {
      html += messageHtml(msg, isLastAssistant(convo, index));
    });
    messages.innerHTML = html;
    if (stick) requestAnimationFrame(() => scrollToBottom(false));
    updateCtxMeter();
    updateComposerState();
  }

  function isLastAssistant(convo, index) {
    for (let i = convo.messages.length - 1; i >= 0; i -= 1) {
      if (convo.messages[i].role === "assistant") return i === index;
    }
    return false;
  }

  function messageHtml(msg, lastAssistant = false) {
    const user = msg.role === "user";
    const images = (msg.images || []).map((src) => `<img src="${esc(src)}" alt="Image jointe" loading="lazy">`).join("");
    const files = (msg.files || []).map((f) => `<span class="miniTag">${esc(f.name)}</span>`).join("");
    const body = user
      ? `${images ? `<div class="msgImages">${images}</div>` : ""}${msg.content ? `<div class="msgUserText">${esc(msg.content)}</div>` : ""}${files ? `<div class="msgFiles">${files}</div>` : ""}`
      : assistantBodyHtml(msg);
    return `<div class="msg ${user ? "user" : "assistant"} ${msg.streaming ? "streaming" : ""} ${msg.error ? "error" : ""}" id="m-${esc(msg.id)}" data-id="${esc(msg.id)}">
      <div class="avatar"><svg><use href="#i-${user ? "user" : "spark"}"/></svg></div>
      <div class="msgBody">
        <div class="bubble">${body || (user ? "" : '<div class="md muted">(réponse vide)</div>')}</div>
        ${metaHtml(msg, user, lastAssistant)}
      </div>
    </div>`;
  }

  function assistantBodyHtml(msg) {
    let html = "";
    if (msg.reasoning) {
      html += `<details class="reasoning" ${msg.streaming ? "open" : ""}>
        <summary>${msg.streaming ? '<span class="spinner"></span>' : '<svg><use href="#i-spark"/></svg>'}<span>Réflexion ${msg.streaming ? "en cours" : "terminée"}</span></summary>
        <div class="reasonBody md">${renderMarkdown(msg.reasoning)}</div>
      </details>`;
    }
    if (msg.content) {
      html += `<div class="md">${renderMarkdown(msg.content)}</div>`;
    } else if (msg.streaming && !msg.reasoning) {
      html += `<div class="md"><span class="thinkingLive"><span class="spinner"></span>Le modèle réfléchit…</span></div>`;
    } else if (!msg.streaming && !msg.content && !msg.reasoning) {
      html += `<div class="md muted">(réponse vide)</div>`;
    }
    if (Array.isArray(msg.sources) && msg.sources.length) {
      const relay = msg.web?.relay === "jina";
      html += `<div class="msgSources">
        <div class="msgSourcesHead"><svg><use href="#i-globe"/></svg><span>Sources web</span>${msg.web?.provider ? `<small>${esc(msg.web.provider)}${relay ? " · relais jina" : ""}</small>` : ""}</div>
        ${relay ? `<p class="sourceNotice">Recherche relayée via r.jina.ai, un service tiers.</p>` : ""}
        <div class="sourceList">${msg.sources.map((source, index) => `<a class="sourceItem" href="${esc(source.url)}" target="_blank" rel="noopener noreferrer">
          <span class="sourceNum">${index + 1}</span>
          <span class="sourceText"><strong>${esc(source.title || source.domain || source.url)}</strong><small>${esc(source.domain || "")}${source.snippet ? ` · ${esc(source.snippet.slice(0, 140))}` : ""}</small></span>
        </a>`).join("")}</div>
      </div>`;
    }
    return html;
  }

  function metaHtml(msg, user, lastAssistant) {
    const bits = [];
    if (msg.streaming) {
      const est = estimateTokens(msg.content + msg.reasoning);
      const secs = msg._t0 ? Math.max(0, (performance.now() - msg._t0) / 1000) : 0;
      bits.push(`<span class="spinner" style="width:10px;height:10px"></span><span>${est} jetons · ${secs.toFixed(0)} s</span>`);
    } else {
      if (msg.meta?.tokens) bits.push(`${fmtNum(msg.meta.tokens)} jetons`);
      else if (msg.content) bits.push(`~${fmtNum(estimateTokens(msg.content))} jetons`);
      if (msg.meta?.tok_s) bits.push(`${fmtNum(msg.meta.tok_s)} tok/s`);
      if (msg.meta?.ttft) bits.push(`TTFT ${fmtNum(msg.meta.ttft)} s`);
      if (msg.meta?.seconds) bits.push(`${fmtNum(msg.meta.seconds)} s`);
      if (msg.stopped) bits.push("interrompu");
      bits.push(fmtTime(msg.ts));
    }
    const actions = msg.streaming ? "" : (user
      ? `<button data-act="copy" data-msg="${esc(msg.id)}"><svg><use href="#i-copy"/></svg>Copier</button>`
      : `<button data-act="copy" data-msg="${esc(msg.id)}"><svg><use href="#i-copy"/></svg>Copier</button>${lastAssistant ? `<button data-act="regen" data-msg="${esc(msg.id)}"><svg><use href="#i-refresh"/></svg>Régénérer</button>` : ""}`);
    const sep = '<span class="dotSep"></span>';
    return `<div class="msgMeta">${bits.map((b) => `<span>${b}</span>`).join(sep)}${actions ? `<span style="flex:1"></span><span class="msgActions">${actions}</span>` : ""}</div>`;
  }

  function updateAssistantElement(msg) {
    const el = document.getElementById(`m-${msg.id}`);
    if (!el) return;
    el.classList.toggle("streaming", !!msg.streaming);
    el.classList.toggle("error", !!msg.error);
    const body = el.querySelector(".msgBody");
    if (!body) return;
    body.innerHTML = `<div class="bubble">${assistantBodyHtml(msg)}</div>${metaHtml(msg, false, true)}`;
  }

  function updateMetaElement(msg, lastAssistant = true) {
    const el = document.getElementById(`m-${msg.id}`);
    if (!el) return;
    const meta = el.querySelector(".msgMeta");
    if (meta) meta.outerHTML = metaHtml(msg, msg.role === "user", lastAssistant);
  }

  function newConversation(select = true) {
    if (state.streaming) { toast("Arrête la génération avant de changer de conversation.", "warn"); return null; }
    state.convos = state.convos.filter((c) => c.id === state.currentId || c.messages.length > 0);
    const convo = { id: uid(), title: "", createdAt: Date.now(), updatedAt: Date.now(), model: state.ui.selectedModel, messages: [] };
    state.convos.unshift(convo);
    if (select) {
      state.currentId = convo.id;
      state.ui.currentId = convo.id;
      saveUi();
      renderConversations();
      showWelcome();
      $("#input").focus();
    }
    saveConvos();
    return convo;
  }

  function selectConversation(id) {
    if (state.streaming) { toast("Arrête la génération avant de changer de conversation.", "warn"); return; }
    const convo = state.convos.find((c) => c.id === id);
    if (!convo) return;
    state.currentId = id;
    state.ui.currentId = id;
    saveUi();
    renderConversations();
    renderConversation();
    closeSidebar();
    $("#input").focus();
  }

  function renameConversation(id) {
    const convo = state.convos.find((c) => c.id === id);
    if (!convo) return;
    const title = window.prompt("Titre de la conversation", convo.title || "Nouvelle conversation");
    if (title == null) return;
    convo.title = title.trim().slice(0, 120);
    convo.updatedAt = Date.now();
    saveConvos(true);
    renderConversations();
  }

  function deleteConversation(id) {
    if (state.streaming) { toast("Arrête la génération avant de supprimer une conversation.", "warn"); return; }
    const convo = state.convos.find((c) => c.id === id);
    if (!convo) return;
    if (!window.confirm(`Supprimer « ${convo.title || "cette conversation"} » ?`)) return;
    state.convos = state.convos.filter((c) => c.id !== id);
    if (state.currentId === id) {
      state.currentId = state.convos[0]?.id || null;
      state.ui.currentId = state.currentId;
      saveUi();
      if (state.currentId) renderConversation();
      else showWelcome();
    }
    saveConvos(true);
    renderConversations();
    deleteServerConversation(id);
  }

  function buildApiMessages(convo) {
    const history = [];
    const system = String(state.config.system_prompt || "").trim();
    if (system) history.push({ role: "system", content: system });
    const limit = Math.max(2, Number(state.config.history_messages) || 24);
    const usable = convo.messages.filter((m) => m.content || (m.images && m.images.length) || (m.files && m.files.length));
    const recent = usable.slice(-limit);
    for (const msg of recent) {
      if (msg.role === "assistant") {
        if (msg.content) history.push({ role: "assistant", content: msg.content });
        continue;
      }
      let text = msg.content || "";
      for (const file of msg.files || []) {
        if (file.kind === "text" && file.content) {
          text += `\n\n[Fichier joint : ${file.name}]\n\`\`\`\n${file.content}\n\`\`\``;
        } else if (file.kind === "workspace") {
          text += `\n\n[Fichier enregistré dans l'espace de travail : ${file.path || file.name}]`;
        }
      }
      if (msg.images && msg.images.length) {
        const parts = [{ type: "text", text: text || "Décris cette image en détail." }];
        for (const url of msg.images) parts.push({ type: "image_url", image_url: { url } });
        history.push({ role: "user", content: parts });
      } else if (text) {
        history.push({ role: "user", content: text });
      }
    }
    return history;
  }

  // ---------------------------------------------------------------------- //
  // Deep Research : recherche iterative cote serveur, suivi en direct ici
  // ---------------------------------------------------------------------- //
  function findMessage(convo, id) {
    return (convo?.messages || []).find((m) => m.id === id) || null;
  }

  function researchProgressHtml(rs) {
    const lines = ["🕵️ **Enquête en cours…**", ""];
    if (rs.mission_label) {
      lines.push(`**Mission :** ${esc(rs.mission_label)}${rs.subject ? ` — ${esc(rs.subject)}` : ""}`);
      if (rs.success) lines.push(`**Preuve attendue :** ${esc(rs.success)}`);
      lines.push("");
    }
    if (rs.question && rs.question !== rs.query) lines.push(`**Question précisée :** ${rs.question}`, "");
    for (const e of (rs.events || []).slice(-12)) {
      if (e.type === "mission") {
        lines.push(`- Mission classée en **${esc(e.label || e.mission || "?")}** : ${(e.checks || []).map((c) => esc(c)).join(" · ")}`);
      } else if (e.type === "brief") {
        lines.push(`- Plan d'enquête : ${(e.queries || []).length} requêtes initiales (planificateur : ${esc(e.plan || "?")})`);
        for (const q of (e.queries || []).slice(0, 4)) lines.push(`  - \`${q}\``);
      } else if (e.type === "action") {
        lines.push(`- **${e.n}.** ${e.label || e.tool}${e.ok === false ? " ⚠ échec" : ""} — ${esc(String(e.reason || "").slice(0, 140))}`);
        if (e.summary) lines.push(`  - ${esc(String(e.summary).slice(0, 220))}`);
      } else if (e.type === "round") {
        lines.push(`- **Tour ${e.round}** — ${(e.queries || []).map((q) => `« ${q} »`).join(", ")}`);
      } else if (e.type === "searched") {
        lines.push(`  - ${e.new_sources} nouvelle(s) source(s) · ${e.sources} au total`);
      } else if (e.type === "notes") {
        lines.push(`  - ${e.added} note(s) consignée(s) · ${e.confirmed || 0} confirmée(s) par plusieurs sources`);
      } else if (e.type === "gaps") {
        lines.push(`  - Lacunes détectées → ${(e.queries || []).map((q) => `« ${q} »`).join(", ")}`);
      } else if (e.type === "step") {
        lines.push(`- ${esc(e.label || "")}…`);
      } else if (e.type === "error" || e.type === "warn") {
        lines.push(`  - ⚠ ${esc(String(e.message || "").slice(0, 160))}`);
      }
    }
    lines.push("", `_⏱ ${Math.round(rs.elapsed || 0)} s · ${rs.actions_count || 0} action(s) · ${rs.notes_count || 0} notes · ${rs.sources_count || 0} sources · clique à nouveau sur Deep Research pour annuler_`);
    return lines.join("\n");
  }

  function finishResearchUi() {
    const btn = $("#deepResearchBtn");
    btn?.classList.remove("on");
    btn?.setAttribute("aria-pressed", "false");
  }

  function completeResearch(rs) {
    const st = state.research;
    if (!st) return;
    state.research = null;
    if (st.timer) clearTimeout(st.timer);
    finishResearchUi();
    const msg = findMessage(st.convo, st.msgId);
    if (!msg) return;
    msg.streaming = false;
    if (rs && rs.report) {
      const mission = rs.mission_label || rs.mission || "Enquête";
      msg.content = rs.partial
        ? `> ⏱ **Budget épuisé** — dossier consolidé à partir des ${rs.notes?.length || 0} notes déjà récoltées.\n\n${rs.report}`
        : rs.report;
      msg.sources = (rs.sources || []).map((s) => ({ title: s.title, url: s.url, domain: s.domain, snippet: "" }));
      msg.web = { provider: `enquête · ${mission} · ${rs.actions_count || rs.round || 0} action(s) · ${rs.plan || ""}`, relay: "" };
      msg.meta = { seconds: rs.elapsed || 0 };
      toast(`Enquête terminée : ${mission}${rs.verdict ? ` — verdict ${rs.verdict}` : ""} · ${rs.sources?.length || 0} sources.`, "ok", 5000);
    } else if (rs && rs.status === "cancelled") {
      msg.content = "🕵️ **Enquête annulée.**";
      toast("Enquête annulée.", "ok", 2000);
    } else {
      msg.content = `🕵️ **Enquête interrompue** : ${esc(rs?.error || "aucune source disponible.")}`;
      toast("Enquête interrompue.", "warn", 4000);
    }
    updateAssistantElement(msg);
    if (isNearBottom()) scrollToBottom(false);
    saveConvos();
    renderConversations();
  }

  function pollResearch() {
    const st = state.research;
    if (!st || !st.running) return;
    st.timer = setTimeout(async () => {
      try {
        const res = await fetch("/api/research/status", { headers: pinHeaders() });
        if (res.ok) {
          const data = await res.json();
          const rs = data.state;
          const msg = findMessage(st.convo, st.msgId);
          if (!data.running) {
            completeResearch(rs && rs.status ? rs : null);
            return;
          }
          if (msg && rs) {
            msg.content = researchProgressHtml(rs);
            if (Array.isArray(rs.sources) && rs.sources.length) {
              msg.sources = rs.sources.map((s) => ({ title: s.title, url: s.url, domain: s.domain, snippet: "" }));
            }
            updateAssistantElement(msg);
            if (isNearBottom()) scrollToBottom(false);
          }
        }
      } catch (err) {
        //Erreur transitoire : on retente au tour suivant.
      }
      pollResearch();
    }, 2500);
  }

  async function startDeepResearch(text) {
    const model = selectedModel();
    if (!model) { toast("Choisis un modèle.", "warn"); return; }
    const ready = await ensureReady();
    if (!ready) return;
    let convo = currentConvo();
    if (!convo) convo = newConversation(true);
    if (!convo) return;

    const now = Date.now();
    const userMsg = { id: uid(), role: "user", content: text, images: [], files: [], meta: { research: true }, ts: now };
    const assistant = {
      id: uid(),
      role: "assistant",
      content: "🕵️ **Enquête en cours…**\n\nClassification de la mission, extraction des identifiants et plan des actions d'enquête.",
      reasoning: "",
      images: [],
      files: [],
      sources: [],
      web: { provider: "enquête", relay: "" },
      meta: {},
      ts: now + 1,
      streaming: true,
      _t0: performance.now(),
    };
    convo.messages.push(userMsg, assistant);
    convo.updatedAt = now;
    convo.model = state.ui.selectedModel;
    if (!convo.title) convo.title = makeTitle(text, []);
    $("#input").value = "";
    autosize();
    $("#welcome").hidden = true;
    $("#messages").insertAdjacentHTML("beforeend", messageHtml(userMsg, false) + messageHtml(assistant, true));
    scrollToBottom(true);
    renderConversations();
    saveConvos();

    const btn = $("#deepResearchBtn");
    btn?.classList.add("on");
    btn?.setAttribute("aria-pressed", "true");
    state.research = { running: true, timer: null, msgId: assistant.id, convo };

    try {
      const res = await fetch("/api/research", {
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/json" }, pinHeaders()),
        body: JSON.stringify({ query: text }),
      });
      if (!res.ok) throw new Error(await readError(res));
    } catch (err) {
      completeResearch({ status: "error", error: String(err?.message || err) });
      return;
    }
    pollResearch();
  }

  // ---------------------------------------------------------------------- //
  // Grande tache (TaskFlow) : plan optionnel + execution tache par tache
  // ---------------------------------------------------------------------- //
  function taskFlowStatusIcon(status) {
    if (status === "done") return "✅";
    if (status === "running") return "▶️";
    if (status === "skip") return "⏭️";
    return "⬜";
  }

  function taskFlowProgressHtml(ts) {
    const lines = ["📋 **Grande tâche en cours…**", ""];
    if (ts.titre && ts.titre !== ts.task) lines.push(`**${ts.titre}**`, "");
    if (ts.mode) {
      lines.push(ts.mode === "planifie"
        ? `_Plan : ${ts.total || (ts.tasks || []).length} sous-tâches, exécutées une par une._`
        : "_Tâche directe (le modèle n'a pas jugé utile de la décomposer)._");
    }
    for (const t of ts.tasks || []) {
      lines.push(`${taskFlowStatusIcon(t.status)} **${t.title}**${t.type === "rechercher" ? " · 🔍 web" : ""}`);
      if (t.status === "done" && t.result) lines.push(`  - ${(t.result || "").split("\n")[0].slice(0, 140)}`);
    }
    for (const e of (ts.events || []).slice(-8)) {
      if (e.type === "revised") {
        if (e.added) lines.push(`- ➕ ${e.added} sous-tâche(s) ajoutée(s) : ${(e.note || "")}`);
        if (e.skipped) lines.push(`- ✂️ ${e.skipped} sous-tâche(s) abandonnée(s)`);
      } else if (e.type === "web") {
        lines.push(`  - 🔍 « ${e.query} » → ${e.sources} source(s)`);
      } else if (e.type === "error" || e.type === "warn") {
        lines.push(`  - ⚠ ${esc(String(e.message || "").slice(0, 160))}`);
      } else if (e.type === "step") {
        lines.push(`- ${esc(e.label || "")}…`);
      }
    }
    lines.push("", `_⏱ ${Math.round(ts.elapsed || 0)} s · ${ts.done_count || 0}/${ts.total || 0} · reclique sur Tâches pour arrêter_`);
    return lines.join("\n");
  }

  function finishTaskFlowUi() {
    const btn = $("#taskFlowBtn");
    btn?.classList.remove("on");
    btn?.setAttribute("aria-pressed", "false");
  }

  function completeTaskFlow(ts) {
    const st = state.taskflow;
    if (!st) return;
    state.taskflow = null;
    if (st.timer) clearTimeout(st.timer);
    finishTaskFlowUi();
    const msg = findMessage(st.convo, st.msgId);
    if (!msg) return;
    msg.streaming = false;
    if (ts && ts.report) {
      msg.content = ts.partial
        ? `> ⏱ **Budget épuisé** — synthèse partielle à partir des ${ts.done_count || 0} sous-tâches réalisées.\n\n${ts.report}`
        : ts.report;
      const sources = [];
      for (const t of ts.tasks || []) for (const s of t.sources || []) sources.push(s);
      msg.sources = sources;
      msg.web = { provider: `tâches · ${ts.mode || "?"} · ${ts.done_count || 0}/${ts.total || 0} sous-tâches`, relay: "" };
      msg.meta = { seconds: ts.elapsed || 0 };
      toast(`Grande tâche terminée : ${ts.done_count || 0}/${ts.total || 0} sous-tâches. Rapport enregistré dans workspace/taches/.`, "ok", 5500);
    } else if (ts && ts.status === "cancelled") {
      msg.content = "📋 **Grande tâche annulée.**";
      toast("Grande tâche annulée.", "ok", 2000);
    } else {
      msg.content = `📋 **Grande tâche interrompue** : ${esc(ts?.error || "erreur inconnue.")}`;
      toast("Grande tâche interrompue.", "warn", 4000);
    }
    updateAssistantElement(msg);
    if (isNearBottom()) scrollToBottom(false);
    saveConvos();
    renderConversations();
  }

  function pollTaskFlow() {
    const st = state.taskflow;
    if (!st || !st.running) return;
    st.timer = setTimeout(async () => {
      try {
        const res = await fetch("/api/tasks/status", { headers: pinHeaders() });
        if (res.ok) {
          const data = await res.json();
          const ts = data.state;
          const msg = findMessage(st.convo, st.msgId);
          if (!data.running) {
            completeTaskFlow(ts && ts.status ? ts : null);
            return;
          }
          if (msg && ts) {
            msg.content = taskFlowProgressHtml(ts);
            updateAssistantElement(msg);
            if (isNearBottom()) scrollToBottom(false);
          }
        }
      } catch (err) {
        //Erreur transitoire : on retente au tour suivant.
      }
      pollTaskFlow();
    }, 2500);
  }

  async function startTaskFlow(text) {
    const model = selectedModel();
    if (!model) { toast("Choisis un modèle.", "warn"); return; }
    const ready = await ensureReady();
    if (!ready) return;
    let convo = currentConvo();
    if (!convo) convo = newConversation(true);
    if (!convo) return;

    const now = Date.now();
    const userMsg = { id: uid(), role: "user", content: text, images: [], files: [], meta: { taskflow: true }, ts: now };
    const assistant = {
      id: uid(),
      role: "assistant",
      content: "📋 **Grande tâche en cours…**\n\nAnalyse de la tâche et décision : décomposer ou traiter directement.",
      reasoning: "",
      images: [],
      files: [],
      sources: [],
      web: { provider: "tâches", relay: "" },
      meta: {},
      ts: now + 1,
      streaming: true,
      _t0: performance.now(),
    };
    convo.messages.push(userMsg, assistant);
    convo.updatedAt = now;
    convo.model = state.ui.selectedModel;
    if (!convo.title) convo.title = makeTitle(text, []);
    $("#input").value = "";
    autosize();
    $("#welcome").hidden = true;
    $("#messages").insertAdjacentHTML("beforeend", messageHtml(userMsg, false) + messageHtml(assistant, true));
    scrollToBottom(true);
    renderConversations();
    saveConvos();

    const btn = $("#taskFlowBtn");
    btn?.classList.add("on");
    btn?.setAttribute("aria-pressed", "true");
    state.taskflow = { running: true, timer: null, msgId: assistant.id, convo };

    try {
      const res = await fetch("/api/tasks", {
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/json" }, pinHeaders()),
        body: JSON.stringify({ task: text }),
      });
      if (!res.ok) throw new Error(await readError(res));
    } catch (err) {
      completeTaskFlow({ status: "error", error: String(err?.message || err) });
      return;
    }
    pollTaskFlow();
  }

  async function sendMessage() {
    if (state.streaming) { stopStreaming(); return; }
    if (state.ensuring) return;
    const input = $("#input");
    const text = input.value.trim();
    const attachments = state.attachments.slice();
    if (!text && !attachments.length) return;

    const model = selectedModel();
    if (!model) { toast("Choisis un modèle.", "warn"); return; }
    const opts = optionsFor(model.name);
    const hasImages = attachments.some((a) => a.kind === "image");
    if (hasImages && (!model.vision || !opts.mmproj)) {
      toast("Ce modèle ne gère pas les images. Choisis Gemma 4 avec son projecteur.", "warn", 6000);
      return;
    }

    const ready = await ensureReady();
    if (!ready) return;

    let convo = currentConvo();
    if (!convo) convo = newConversation(true);
    if (!convo) return;

    const now = Date.now();
    const userMsg = {
      id: uid(),
      role: "user",
      content: text,
      images: attachments.filter((a) => a.kind === "image").map((a) => a.dataUrl),
      files: attachments.filter((a) => a.kind !== "image").map((a) => ({
        name: a.name,
        kind: a.kind,
        content: a.kind === "text" ? a.content : "",
        path: a.kind === "workspace" ? a.path : "",
      })),
      meta: {},
      ts: now,
    };
    const assistant = {
      id: uid(),
      role: "assistant",
      content: "",
      reasoning: "",
      images: [],
      files: [],
      sources: [],
      web: null,
      meta: {},
      ts: now + 1,
      streaming: true,
      _t0: performance.now(),
    };
    convo.messages.push(userMsg, assistant);
    convo.updatedAt = now;
    convo.model = state.ui.selectedModel;
    if (!convo.title) convo.title = makeTitle(text, attachments);
    input.value = "";
    state.attachments = [];
    autosize();
    renderAttachments();
    $("#welcome").hidden = true;
    $("#messages").insertAdjacentHTML("beforeend", messageHtml(userMsg, false) + messageHtml(assistant, true));
    scrollToBottom(true);
    updateCtxMeter();
    updateComposerState();
    renderConversations();
    saveConvos();
    await generateReply(convo, assistant);
  }

  async function generateReply(convo, assistant) {
    state.streaming = true;
    assistant._t0 = performance.now();
    state.controller = new AbortController();
    updateComposerState();
    updateEngineUI();

    const t0 = performance.now();
    let firstAt = null;
    let usage = null;
    let finish = "";
    let lastPaint = 0;
    let pendingPaint = 0;

    const paint = () => {
      const now = performance.now();
      if (now - lastPaint < 70) {
        if (!pendingPaint) pendingPaint = requestAnimationFrame(() => { pendingPaint = 0; paint(); });
        return;
      }
      lastPaint = now;
      updateAssistantElement(assistant);
      if (isNearBottom()) scrollToBottom(false);
    };

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/json" }, pinHeaders()),
        body: JSON.stringify({
          messages: buildApiMessages(convo),
          temperature: numOr(state.config.temperature, 0.2),
          max_tokens: numOr(state.config.max_tokens, 768),
          top_p: numOr(state.config.top_p, 0.95),
          thinking: !optionsFor(state.ui.selectedModel).disable_thinking,
          web_search: !!state.ui.webSearch,
        }),
        signal: state.controller.signal,
      });
      if (!res.ok) {
        const message = await readError(res);
        if (res.status === 401) showPinModal();
        const error = new Error(message);
        error.status = res.status;
        throw error;
      }
      if (!res.body) throw new Error("Le navigateur ne peut pas lire le flux de réponse.");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let newline = buffer.indexOf("\n");
        while (newline >= 0) {
          let line = buffer.slice(0, newline);
          buffer = buffer.slice(newline + 1);
          if (line.endsWith("\r")) line = line.slice(0, -1);
          if (line.startsWith("data:")) {
            const data = line.slice(5).trim();
            if (data && data !== "[DONE]") {
              let obj = null;
              try { obj = JSON.parse(data); } catch { obj = null; }
              if (obj) {
                if (obj.type === "web") {
                  assistant.sources = Array.isArray(obj.sources) ? obj.sources : [];
                  assistant.web = {
                    query: String(obj.query || ""),
                    provider: String(obj.provider || ""),
                    relay: String(obj.relay || ""),
                    errors: Array.isArray(obj.errors) ? obj.errors : [],
                  };
                  if (obj.error) toast(`Recherche web : ${obj.error}`, "warn", 6000);
                  else if (obj.relay) toast("Recherche via le relais r.jina.ai (service tiers).", "warn", 6000);
                  paint();
                  newline = buffer.indexOf("\n");
                  continue;
                }
                if (obj.error) throw new Error(obj.error.message || (typeof obj.error === "string" ? obj.error : "Erreur du moteur"));
                const choice = obj.choices && obj.choices[0];
                if (choice) {
                  const delta = choice.delta || {};
                  const reasoning = delta.reasoning_content ?? delta.reasoning;
                  if (reasoning) {
                    assistant.reasoning += reasoning;
                  }
                  if (delta.content) {
                    assistant.content += delta.content;
                    if (firstAt === null) firstAt = performance.now();
                  }
                  if (choice.finish_reason) finish = String(choice.finish_reason);
                }
                if (obj.usage) usage = obj.usage;
                paint();
              }
            }
          }
          newline = buffer.indexOf("\n");
        }
      }
    } catch (error) {
      if (error.name === "AbortError") {
        assistant.stopped = true;
      } else {
        assistant.error = true;
        assistant.content += `${assistant.content ? "\n\n" : ""}**Erreur :** ${error.message || error}`;
        if (error.status === 401) showPinModal();
        jsonError(error);
      }
    } finally {
      if (pendingPaint) cancelAnimationFrame(pendingPaint);
      assistant.streaming = false;
      state.streaming = false;
      state.controller = null;
      const end = performance.now();
      const completion = Number(usage?.completion_tokens) || estimateTokens(assistant.content);
      const genSeconds = firstAt ? (end - firstAt) / 1000 : (end - t0) / 1000;
      assistant.meta = {
        tokens: completion,
        prompt_tokens: Number(usage?.prompt_tokens) || null,
        ttft: firstAt ? Number(((firstAt - t0) / 1000).toFixed(2)) : null,
        seconds: Number(((end - t0) / 1000).toFixed(2)),
        tok_s: completion && genSeconds > 0.05 ? Number((completion / genSeconds).toFixed(1)) : null,
        finish: assistant.stopped ? "interrupted" : (finish || "stop"),
      };
      assistant.ts = Date.now();
      convo.updatedAt = Date.now();
      if (!convo.title) convo.title = makeTitle(assistant.content || "Conversation", []);
      saveConvos();
      renderConversations();
      renderConversation(false);
      updateComposerState();
      updateEngineUI();
    }
  }

  function stopStreaming() {
    if (!state.streaming) return;
    try { state.controller?.abort(); } catch { /* ignore */ }
  }

  function makeTitle(text, attachments) {
    const cleaned = String(text || "").replace(/[#>*_`[\]()]/g, " ").replace(/\s+/g, " ").trim();
    if (cleaned) return cleaned.slice(0, 60);
    if (attachments.some((a) => a.kind === "image")) return "Analyse d'image";
    if (attachments.length) return `Fichier : ${attachments[0].name}`.slice(0, 60);
    return "Nouvelle conversation";
  }

  async function regenerateLast() {
    if (state.streaming) return;
    const convo = currentConvo();
    if (!convo) return;
    let index = -1;
    for (let i = convo.messages.length - 1; i >= 0; i -= 1) {
      if (convo.messages[i].role === "assistant") { index = i; break; }
    }
    if (index < 0) { toast("Aucune réponse à régénérer.", "warn"); return; }
    if (index !== convo.messages.length - 1) { toast("Seule la dernière réponse peut être régénérée.", "warn"); return; }
    const ready = await ensureReady();
    if (!ready) return;
    convo.messages.splice(index, 1);
    const assistant = {
      id: uid(), role: "assistant", content: "", reasoning: "", images: [], files: [], meta: {},
      ts: Date.now(), streaming: true, _t0: performance.now(),
    };
    convo.messages.push(assistant);
    convo.updatedAt = Date.now();
    renderConversation();
    scrollToBottom(true);
    await generateReply(convo, assistant);
  }

  /* ---------------- attachments ---------------- */

  function renderAttachments() {
    const wrap = $("#attachments");
    if (!wrap) return;
    wrap.hidden = !state.attachments.length;
    wrap.innerHTML = state.attachments.map((att, index) => {
      const isImage = att.kind === "image";
      return `<div class="attachChip" title="${esc(att.name)}">
        ${isImage ? `<img src="${esc(att.dataUrl)}" alt="">` : '<svg><use href="#i-file"/></svg>'}
        <span>${esc(att.name)}</span>
        <button data-remove-attachment="${index}" aria-label="Retirer"><svg><use href="#i-x"/></svg></button>
      </div>`;
    }).join("");
    updateComposerState();
  }

  function loadImage(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("Image illisible")); };
      img.src = url;
    });
  }

  async function compressImage(file) {
    const img = await loadImage(file);
    let maxSide = 1024;
    let quality = 0.82;
    const render = () => {
      const scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
      const w = Math.max(1, Math.round(img.naturalWidth * scale));
      const h = Math.max(1, Math.round(img.naturalHeight * scale));
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(img, 0, 0, w, h);
      return { dataUrl: canvas.toDataURL("image/jpeg", quality), w, h };
    };
    let out = render();
    while (out.dataUrl.length > 900 * 1024 && (quality > 0.5 || maxSide > 640)) {
      if (quality > 0.5) quality -= 0.12;
      else maxSide = Math.round(maxSide * 0.8);
      out = render();
    }
    return {
      kind: "image",
      name: file.name,
      dataUrl: out.dataUrl,
      width: out.w,
      height: out.h,
      size: Math.round(out.dataUrl.length * 0.75),
    };
  }

  function slug(name) {
    return String(name || "fichier").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^\w.\- ]+/g, "_").replace(/\s+/g, "-").slice(0, 80) || "fichier";
  }

  async function addFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    for (const file of files) {
      if (state.attachments.length >= MAX_ATTACHMENTS) {
        toast(`Maximum ${MAX_ATTACHMENTS} pièces jointes par message.`, "warn");
        break;
      }
      try {
        if (file.type.startsWith("image/")) {
          const image = await compressImage(file);
          state.attachments.push(image);
        } else if ((TEXT_EXT.test(file.name) || file.type.startsWith("text/")) && file.size <= MAX_TEXT_FILE) {
          const content = await file.text();
          state.attachments.push({ kind: "text", name: file.name, content, size: file.size });
        } else {
          const path = `uploads/${Date.now()}-${slug(file.name)}`;
          const res = await fetch(`/api/files/upload?name=${encodeURIComponent(path)}`, {
            method: "POST", headers: pinHeaders(), body: file,
          });
          if (!res.ok) throw new Error(await readError(res));
          state.attachments.push({ kind: "workspace", name: file.name, path, size: file.size });
          toast(`« ${file.name} » importé dans l'espace de travail.`, "ok", 3000);
          if (!$("#panel").hidden && state.panelTab === "files") loadFiles();
        }
      } catch (error) {
        jsonError(error);
      }
    }
    renderAttachments();
    autosize();
  }

  /* ---------------- pdf / ocr ---------------- */

  const pdfLimitMb = () => Math.max(1, Number(state.config.max_pdf_mb) || 50);

  function setPdfError(message) {
    const box = $("#pdfError");
    if (!box) return;
    box.hidden = !message;
    box.textContent = message || "";
  }

  function setPdfBusy(busy) {
    state.pdf.busy = busy;
    const disabled = !!busy;
    ["pdfFileInput", "pdfLang", "pdfMode", "pdfDpi", "pdfPages", "pdfEnhance", "pdfClear"].forEach((id) => {
      const el = $(`#${id}`);
      if (el) el.disabled = disabled;
    });
    const start = $("#pdfStart");
    const cancel = $("#pdfCancel");
    if (start) start.disabled = disabled || !state.pdf.file;
    if (cancel) cancel.disabled = !disabled;
    const attach = $("#pdfAttach");
    if (attach) attach.disabled = disabled || !state.pdf.text;
  }

  function setPdfProgress(done, total) {
    const fill = $("#pdfProgressFill");
    const text = $("#pdfProgressText");
    const wrap = $("#pdfProgress");
    if (!fill || !text || !wrap) return;
    wrap.hidden = false;
    const percent = total > 0 ? Math.max(0, Math.min(100, (done / total) * 100)) : 0;
    fill.style.width = `${percent}%`;
    text.textContent = total > 0 ? `OCR ${done}/${total} page${total > 1 ? "s" : ""}…` : "Préparation du document…";
  }

  function resetPdfResult() {
    state.pdf.text = "";
    state.pdf.stats = null;
    const card = $("#pdfResultCard");
    if (card) card.hidden = true;
    const result = $("#pdfResult");
    if (result) result.value = "";
    const stats = $("#pdfStats");
    if (stats) stats.textContent = "";
    const attach = $("#pdfAttach");
    if (attach) attach.disabled = true;
  }

  function updatePdfFileUi() {
    const file = state.pdf.file;
    const row = $("#pdfFileRow");
    const drop = $("#pdfDrop");
    const title = $("#pdfDropTitle");
    const hint = $("#pdfDropHint");
    if (row) row.hidden = !file;
    if (drop) drop.hidden = !!file;
    if (title) title.textContent = file ? file.name : "Choisir un PDF";
    if (hint) hint.textContent = file ? "PDF sélectionné" : `Glisse un livre ici · ${pdfLimitMb()} Mo max`;
    if (file) {
      $("#pdfFileName").textContent = file.name;
      $("#pdfFileSize").textContent = `${fmtBytes(file.size)} · ${pdfLimitMb()} Mo max`;
    }
    setPdfBusy(state.pdf.busy);
  }

  function setPdfFile(file) {
    if (!file) return;
    const isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name || "");
    if (!isPdf) {
      setPdfError("Choisis un fichier PDF.");
      return;
    }
    if (file.size > pdfLimitMb() * 1024 * 1024) {
      setPdfError(`PDF trop volumineux : ${fmtBytes(file.size)} (limite ${pdfLimitMb()} Mo).`);
      return;
    }
    state.pdf.file = file;
    setPdfError("");
    resetPdfResult();
    updatePdfFileUi();
    const progress = $("#pdfProgress");
    if (progress) progress.hidden = true;
  }

  async function loadPdfStatus() {
    const badge = $("#pdfEngineBadge");
    if (!badge) return;
    try {
      const info = await api("/api/pdf/status");
      const ready = info.available && info.arabic_model;
      badge.textContent = ready ? "OCR AR" : "OCR !";
      badge.classList.toggle("ready", ready);
      badge.classList.toggle("error", !ready);
      badge.title = ready
        ? `PyMuPDF ${info.pymupdf_version} · RapidOCR · modèle arabe ${info.arabic_model_mb} Mo`
        : "PyMuPDF, RapidOCR ou le modèle arabe est absent.";
    } catch {
      badge.textContent = "OCR !";
      badge.classList.remove("ready");
      badge.classList.add("error");
    }
  }

  async function startPdfExtract() {
    if (state.pdf.busy) return;
    const file = state.pdf.file;
    if (!file) {
      toast("Choisis d'abord un PDF.", "warn");
      return;
    }
    const params = new URLSearchParams({
      name: file.name,
      mode: $("#pdfMode")?.value || "auto",
      dpi: $("#pdfDpi")?.value || "200",
      pages: $("#pdfPages")?.value.trim() || "",
      lang: $("#pdfLang")?.value || "ar",
      enhance: $("#pdfEnhance")?.checked ? "true" : "false",
    });
    setPdfError("");
    resetPdfResult();
    state.pdf.jobId = "";
    setPdfBusy(true);
    setPdfProgress(0, 0);
    try {
      const res = await fetch(`/api/pdf/jobs?${params.toString()}`, {
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/pdf" }, pinHeaders()),
        body: file,
      });
      if (!res.ok) throw new Error(await readError(res));
      const job = await res.json();
      state.pdf.jobId = job.id;
      pollPdfJob(job.id);
    } catch (error) {
      setPdfBusy(false);
      const progress = $("#pdfProgress");
      if (progress) progress.hidden = true;
      setPdfError(error.message || "Extraction impossible.");
      jsonError(error);
    }
  }

  async function pollPdfJob(id) {
    if (state.pdf.jobId !== id) return;
    try {
      const job = await api(`/api/pdf/jobs/${id}`);
      if (state.pdf.jobId !== id) return;
      if (job.status === "done") {
        finishPdfJob(job);
        return;
      }
      if (job.status === "error" || job.status === "cancelled") {
        setPdfBusy(false);
        const progress = $("#pdfProgress");
        if (progress) progress.hidden = true;
        if (job.status === "error") {
          setPdfError(job.error || "Extraction impossible.");
          jsonError(new Error(job.error || "Extraction impossible."));
        } else {
          toast("Extraction annulée.", "warn");
        }
        return;
      }
      setPdfProgress(job.progress || 0, job.total || 0);
      state.pdf.poll = setTimeout(() => pollPdfJob(id), 850);
    } catch (error) {
      setPdfBusy(false);
      setPdfError(error.message || "Suivi de la tâche impossible.");
      jsonError(error);
    }
  }

  function finishPdfJob(job) {
    setPdfBusy(false);
    const progress = $("#pdfProgress");
    if (progress) progress.hidden = true;
    state.pdf.text = job.text || "";
    state.pdf.stats = job;
    const result = $("#pdfResult");
    if (result) result.value = state.pdf.text;
    const card = $("#pdfResultCard");
    if (card) card.hidden = !state.pdf.text;
    const stats = $("#pdfStats");
    if (stats) {
      const seconds = Math.max(0.1, Number(job.ms || 0) / 1000);
      stats.textContent = `${job.pages_selected || 0} page(s) · ${fmtNum(job.chars || 0)} car. · ${seconds.toFixed(1)} s · ${job.pages_ocr || 0} OCR`;
    }
    const attach = $("#pdfAttach");
    if (attach) attach.disabled = !state.pdf.text;
    if (!state.pdf.text) {
      toast("Aucun texte détecté. Essaie le mode OCR ou 300 DPI.", "warn", 6500);
    } else {
      toast(`Texte extrait : ${job.pages_selected} page(s), ${fmtNum(job.chars)} caractères.`, "ok", 5000);
    }
  }

  async function cancelPdfExtract() {
    const id = state.pdf.jobId;
    if (!id) return;
    const cancel = $("#pdfCancel");
    if (cancel) cancel.disabled = true;
    const text = $("#pdfProgressText");
    if (text) text.textContent = "Annulation…";
    try {
      await api(`/api/pdf/jobs/${id}`, { method: "DELETE" });
    } catch (error) {
      jsonError(error);
    }
  }

  function attachPdfToChat() {
    const text = state.pdf.text;
    if (!text) return;
    if (state.attachments.length >= MAX_ATTACHMENTS) {
      toast(`Maximum ${MAX_ATTACHMENTS} pièces jointes par message.`, "warn");
      return;
    }
    if (text.length > 120000 && !window.confirm("Ce texte est très long et peut dépasser le contexte du modèle. Le joindre quand même ?")) return;
    const base = (state.pdf.file?.name || state.pdf.stats?.name || "document").replace(/\.pdf$/i, "");
    state.attachments.push({
      kind: "text",
      name: `${base}.ocr.txt`,
      content: text,
      size: new Blob([text]).size,
    });
    renderAttachments();
    toast("Texte OCR joint au prochain message.", "ok", 4200);
  }

  function downloadPdfText() {
    if (!state.pdf.text) return;
    const base = (state.pdf.file?.name || state.pdf.stats?.name || "document").replace(/\.pdf$/i, "");
    const blob = new Blob([state.pdf.text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${base}.ocr.txt`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1200);
  }

  async function copyPdfText() {
    if (!state.pdf.text) return;
    try {
      await navigator.clipboard.writeText(state.pdf.text);
      toast("Texte copié.", "ok", 2200);
    } catch {
      toast("Copie impossible dans ce navigateur.", "warn");
    }
  }

  async function savePdfWorkspace() {
    if (!state.pdf.text) return;
    const base = slug((state.pdf.file?.name || state.pdf.stats?.name || "document").replace(/\.pdf$/i, ""));
    const name = `ocr/${base}.txt`;
    const payload = { name, content: state.pdf.text, overwrite: false };
    try {
      try {
        await api("/api/files/save", { method: "POST", json: payload });
      } catch (error) {
        if (error.status !== 409) throw error;
        if (!window.confirm(`« ${name} » existe déjà. Remplacer ?`)) return;
        payload.overwrite = true;
        await api("/api/files/save", { method: "POST", json: payload });
      }
      toast(`Enregistré dans ${name}.`, "ok", 4200);
      if (state.panelTab === "files") loadFiles();
    } catch (error) {
      jsonError(error);
    }
  }

  /* ---------------- composer ---------------- */

  function autosize() {
    const input = $("#input");
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 190)}px`;
  }

  function updateComposerState() {
    const btn = $("#sendBtn");
    if (!btn) return;
    const streaming = state.streaming;
    btn.classList.toggle("stop", streaming);
    btn.innerHTML = `<svg><use href="#i-${streaming ? "stop" : "send"}"/></svg>`;
    btn.title = streaming ? "Arrêter la génération" : "Envoyer";
    btn.setAttribute("aria-label", btn.title);
    btn.disabled = !streaming && (state.ensuring || !state.ui.selectedModel);
    const model = selectedModel();
    const opts = optionsFor(state.ui.selectedModel);
    const thinking = $("#thinkingBtn");
    thinking.hidden = !model?.reasoning;
    thinking.classList.toggle("on", !opts.disable_thinking);
    thinking.title = opts.disable_thinking ? "Réflexion désactivée" : "Réflexion activée";
    const webBtn = $("#webBtn");
    if (webBtn) {
      webBtn.classList.toggle("on", !!state.ui.webSearch);
      webBtn.setAttribute("aria-pressed", state.ui.webSearch ? "true" : "false");
      webBtn.title = state.ui.webSearch
        ? "Recherche web activée : la question sera envoyée à un moteur en ligne"
        : "Recherche web désactivée (100 % local)";
    }
    const visionReady = !!(model?.vision && opts.mmproj);
    $("#composerHint").textContent = state.attachments.length
      ? `${state.attachments.length} pièce${state.attachments.length > 1 ? "s" : ""} jointe${state.attachments.length > 1 ? "s" : ""}`
      : (visionReady ? `${model.label} · vision disponible` : "");
    updateCtxMeter();
    updateEngineHint();
  }

  function updateEngineHint() {
    const hint = $("#engineHint");
    if (!hint) return;
    const st = state.status || {};
    if (st.loading) {
      hint.textContent = "Chargement du moteur…";
      hint.classList.add("busy");
      return;
    }
    hint.classList.remove("busy");
    if (st.running) {
      const active = st.active || {};
      hint.textContent = `${active.threads || "?"} threads · ${fmtNum(st.ram_mb)} Mo`;
    } else {
      hint.textContent = st.error ? "Erreur moteur" : "Moteur arrêté";
    }
  }

  function updateCtxMeter() {
    const meter = $("#ctxMeter");
    if (!meter) return;
    const model = selectedModel();
    if (!model) { meter.textContent = ""; return; }
    const convo = currentConvo();
    let chars = String(state.config.system_prompt || "").length;
    for (const msg of convo?.messages || []) {
      chars += (msg.content || "").length;
      chars += (msg.images?.length || 0) * 3300;
    }
    const estimate = Math.ceil(chars / 3.7);
    const context = state.status?.active?.context || optionsFor(model.name).context || 4096;
    meter.textContent = `~${fmtNum(estimate)} / ${context}`;
    meter.title = `Environ ${estimate} jetons utilisés sur ${context}`;
  }

  /* ---------------- settings ---------------- */

  function syncSettingsForm() {
    const model = selectedModel();
    const setModel = $("#setModel");
    if (setModel) {
      setModel.innerHTML = state.models.map((m) => `<option value="${esc(m.name)}">${esc(m.label)} · ${m.mb} Mo</option>`).join("");
      if (state.ui.selectedModel) setModel.value = state.ui.selectedModel;
    }
    const setProjector = $("#setProjector");
    if (setProjector) {
      setProjector.innerHTML = `<option value="">Aucun (texte uniquement)</option>` + state.projectors.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
      setProjector.value = state.ui.selectedProjector || "";
      setProjector.disabled = !model?.vision;
    }
    const opts = optionsFor(state.ui.selectedModel);
    if ($("#setThreads")) $("#setThreads").value = opts.threads;
    if ($("#setContext")) $("#setContext").value = opts.context;
    if ($("#setFa")) $("#setFa").checked = !!opts.flash_attn;
    if ($("#setThinking")) $("#setThinking").checked = !!opts.disable_thinking;
    if ($("#setSystem")) $("#setSystem").value = state.config.system_prompt || "";
    if ($("#setTemp")) $("#setTemp").value = state.config.temperature ?? 0.7;
    if ($("#tempVal")) $("#tempVal").textContent = fmtNum(state.config.temperature ?? 0.7);
    if ($("#setMaxTokens")) $("#setMaxTokens").value = state.config.max_tokens ?? 768;
    if ($("#setTopP")) $("#setTopP").value = state.config.top_p ?? 0.95;
    if ($("#setHistory")) $("#setHistory").value = state.config.history_messages ?? 24;
    if ($("#setSearxngUrl")) $("#setSearxngUrl").value = state.config.searxng_url || "";
    if ($("#setWebPages")) $("#setWebPages").value = state.config.web_search_pages ?? 3;
    if ($("#setWebTimeout")) $("#setWebTimeout").value = state.config.web_search_timeout ?? 8;
    if ($("#setWebRelay")) $("#setWebRelay").checked = state.config.web_search_relay !== false;
    if ($("#setWebDepth")) $("#setWebDepth").value = String(state.config.web_search_depth ?? 2);
    if ($("#setWebResults")) $("#setWebResults").value = state.config.web_search_results ?? 8;
    if ($("#setWebPlanner")) $("#setWebPlanner").checked = state.config.web_search_planner !== false;
    if ($("#setResearchRounds")) $("#setResearchRounds").value = state.config.web_search_research_rounds ?? 4;
    if ($("#setResearchBudget")) $("#setResearchBudget").value = state.config.web_search_research_budget ?? 240;
    if ($("#setTaskflowMax")) $("#setTaskflowMax").value = state.config.taskflow_max_tasks ?? 6;
    if ($("#setTaskflowBudget")) $("#setTaskflowBudget").value = state.config.taskflow_budget ?? 420;
    if ($("#setPin")) $("#setPin").value = "";
    $$("#themeSeg button").forEach((b) => b.classList.toggle("active", b.dataset.themeChoice === state.ui.theme));
  }

  function saveModelOptionsFromForm() {
    const name = state.ui.selectedModel;
    if (!name) return;
    const model = modelBy(name);
    const opts = {
      threads: clamp($("#setThreads").value, 1, 64, 4),
      context: clamp($("#setContext").value, 512, 32768, 4096),
      flash_attn: $("#setFa").checked,
      disable_thinking: $("#setThinking").checked,
      mmproj: model?.vision ? ($("#setProjector").value || "") : "",
    };
    state.modelOptions[name] = opts;
    state.ui.selectedProjector = opts.mmproj;
    saveModelOptions();
    saveUi();
    updateComposerState();
    renderTopbar();
  }

  async function testSearxng() {
    const input = $("#setSearxngUrl");
    const button = $("#testSearxng");
    const status = $("#searxngStatus");
    const url = input ? input.value.trim() : "";
    if (!url) {
      if (status) status.textContent = "Renseigne d'abord une URL SearXNG.";
      toast("Renseigne une URL SearXNG.", "warn");
      return;
    }
    if (status) status.textContent = "Test de l'instance en cours...";
    if (button) button.disabled = true;
    try {
      const result = await api(`/api/web/searxng/test?url=${encodeURIComponent(url)}`);
      if (status) {
        status.textContent = result.ok
          ? `Instance accessible : ${result.results} résultat(s) JSON reçu(s).`
          : `Échec : ${result.error}`;
      }
      toast(result.ok ? "SearXNG répond correctement." : `SearXNG : ${result.error}`, result.ok ? "ok" : "error");
    } catch (error) {
      if (status) status.textContent = `Échec : ${error.message || "instance inaccessible"}`;
      jsonError(error);
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function saveServerConfig() {
    try {
      const payload = {
        system_prompt: $("#setSystem").value,
        temperature: Number($("#setTemp").value),
        max_tokens: Number($("#setMaxTokens").value),
        top_p: Number($("#setTopP").value),
        history_messages: Number($("#setHistory").value),
        searxng_url: $("#setSearxngUrl")?.value.trim() || "",
        web_search_pages: Number($("#setWebPages")?.value || 3),
        web_search_timeout: Number($("#setWebTimeout")?.value || 8),
        web_search_relay: $("#setWebRelay")?.checked !== false,
        web_search_depth: Number($("#setWebDepth")?.value ?? 2),
        web_search_results: Number($("#setWebResults")?.value || 8),
        web_search_planner: $("#setWebPlanner")?.checked !== false,
        web_search_research_rounds: Number($("#setResearchRounds")?.value || 4),
        web_search_research_budget: Number($("#setResearchBudget")?.value || 240),
        taskflow_max_tasks: Number($("#setTaskflowMax")?.value || 6),
        taskflow_budget: Number($("#setTaskflowBudget")?.value || 420),
      };
      const config = await api("/api/config", { method: "PUT", json: payload });
      state.config = Object.assign({}, state.config, config);
      toast("Réglages enregistrés.", "ok");
      syncSettingsForm();
      updateCtxMeter();
    } catch (error) {
      jsonError(error);
    }
  }

  async function savePin() {
    const pin = $("#setPin").value.trim();
    try {
      const result = await api("/api/config", { method: "PUT", json: { pin } });
      if (result.pin_set) {
        state.pin = pin;
        rememberPin(pin, true);
        if (state.info) state.info.pin_required = true;
        toast("PIN activé.", "ok");
      } else {
        state.pin = "";
        rememberPin("", false);
        if (state.info) state.info.pin_required = false;
        toast("PIN désactivé.", "ok");
      }
      $("#setPin").value = "";
      renderApiDocs();
    } catch (error) {
      jsonError(error);
    }
  }

  function lockNow() {
    state.pin = "";
    rememberPin("", false);
    showPinModal();
  }

  /* ---------------- files ---------------- */

  function normalizeFolders(list) {
    if (!Array.isArray(list)) return [];
    return list.map((item) => {
      if (typeof item === "string") {
        const path = item.replace(/\\/g, "/").replace(/\/+$/, "");
        return path ? { path, name: path.split("/").pop() || path } : null;
      }
      if (!item || typeof item !== "object") return null;
      const path = String(item.path || item.name || item.folder || "").replace(/\\/g, "/").replace(/\/+$/, "");
      if (!path) return null;
      return { path, name: String(item.name || path.split("/").pop() || path) };
    }).filter(Boolean);
  }

  async function loadFiles() {
    try {
      const data = await api("/api/files");
      state.files = data.files || [];
      state.folders = normalizeFolders(data.folders || data.directories || []);
      if ($("#wsPath")) $("#wsPath").textContent = data.workspace || "";
      if ($("#fileCount")) $("#fileCount").textContent = (state.files.length + state.folders.length) ? String(state.files.length + state.folders.length) : "";
      renderFiles();
    } catch (error) {
      if ($("#fileList")) $("#fileList").innerHTML = `<div class="emptyState">${esc(error.message)}</div>`;
    }
  }

  function renderFiles() {
    const list = $("#fileList");
    if (!list) return;
    if (!state.files.length && !state.folders.length) {
      list.innerHTML = `<div class="emptyState">Aucun fichier. Importe un document ou crée un fichier texte.</div>`;
      return;
    }
    const folders = state.folders.map((folder) => `<div class="fileItem folderItem" data-folder="${esc(folder.path)}">
      <svg><use href="#i-folder"/></svg>
      <span class="fileMeta"><strong>${esc(folder.name)}</strong><small>Dossier · ${esc(folder.path)}</small></span>
    </div>`).join("");
    const files = state.files.map((file) => `<div class="fileItem" data-file="${esc(file.name)}" role="button" tabindex="0">
      <svg><use href="#i-file"/></svg>
      <span class="fileMeta"><strong>${esc(file.name)}</strong><small>${fmtBytes(file.size)} · ${fmtDate(file.mtime * 1000)}</small></span>
      <span class="fileTools">
        <button data-fact="open" title="Ouvrir"><svg><use href="#i-edit"/></svg></button>
        <button data-fact="download" title="Télécharger"><svg><use href="#i-download"/></svg></button>
        <button data-fact="delete" class="del" title="Supprimer"><svg><use href="#i-trash"/></svg></button>
      </span>
    </div>`).join("");
    list.innerHTML = folders + files;
  }

  function openFolderModal() {
    const modal = $("#folderModal");
    if (!modal) return;
    const input = $("#folderName");
    const errorEl = $("#folderError");
    if (input) input.value = "";
    if (errorEl) { errorEl.hidden = true; errorEl.textContent = ""; }
    modal.hidden = false;
    if (input) setTimeout(() => input.focus(), 50);
  }

  function closeFolderModal() {
    const modal = $("#folderModal");
    if (modal) modal.hidden = true;
  }

  async function createFolder() {
    const input = $("#folderName");
    const errorEl = $("#folderError");
    const path = String(input?.value || "").trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
    if (!path) {
      if (errorEl) { errorEl.hidden = false; errorEl.textContent = "Donne un nom au dossier."; }
      return;
    }
    const button = $("#folderCreate");
    if (button) button.disabled = true;
    try {
      await api("/api/files/folder", { method: "POST", json: { path } });
      closeFolderModal();
      toast("Dossier créé.", "ok");
      loadFiles();
    } catch (error) {
      if (errorEl) {
        errorEl.hidden = false;
        errorEl.textContent = error.message;
      } else {
        jsonError(error);
      }
    } finally {
      if (button) button.disabled = false;
    }
  }

  function openFileEditor(name = "", content = "", isNew = true) {
    state.fileEditing = { name, isNew };
    $("#fileModalTitle").textContent = isNew ? "Nouveau fichier" : name;
    $("#fileModalPath").textContent = name ? `/workspace/${name}` : "workspace/";
    const nameInput = $("#fileModalName");
    nameInput.value = name;
    nameInput.disabled = !isNew;
    $("#fileModalContent").value = content;
    $("#fileModalError").hidden = true;
    $("#fileModalDelete").hidden = isNew;
    $("#fileModalDownload").hidden = isNew;
    $("#fileModal").hidden = false;
    setTimeout(() => (isNew ? nameInput : $("#fileModalContent")).focus(), 50);
  }

  async function openFile(name) {
    try {
      const data = await api(`/api/files/content?name=${encodeURIComponent(name)}`);
      if (data.binary) {
        toast("Fichier binaire : utilise le téléchargement.", "warn");
        return;
      }
      openFileEditor(data.name, data.content, false);
    } catch (error) {
      jsonError(error);
    }
  }

  async function saveFileEditor() {
    const name = $("#fileModalName").value.trim().replace(/\\/g, "/");
    const content = $("#fileModalContent").value;
    const errorEl = $("#fileModalError");
    if (!name) {
      errorEl.hidden = false;
      errorEl.textContent = "Donne un nom au fichier.";
      return;
    }
    try {
      const payload = { name, content, overwrite: !state.fileEditing?.isNew };
      try {
        await api("/api/files/save", { method: "POST", json: payload });
      } catch (error) {
        if (error.status === 409) {
          if (!window.confirm(`« ${name} » existe déjà. Remplacer son contenu ?`)) return;
          await api("/api/files/save", { method: "POST", json: { name, content, overwrite: true } });
        } else {
          throw error;
        }
      }
      $("#fileModal").hidden = true;
      toast("Fichier enregistré.", "ok");
      loadFiles();
    } catch (error) {
      errorEl.hidden = false;
      errorEl.textContent = error.message;
    }
  }

  async function deleteFile(name, skipConfirm = false) {
    if (!skipConfirm && !window.confirm(`Supprimer « ${name} » ?`)) return false;
    try {
      await api(`/api/files?name=${encodeURIComponent(name)}`, { method: "DELETE" });
      toast("Fichier supprimé.", "ok");
      loadFiles();
      return true;
    } catch (error) {
      jsonError(error);
      return false;
    }
  }

  async function downloadFile(name) {
    try {
      const res = await fetch(`/api/files/download?name=${encodeURIComponent(name)}`, { headers: pinHeaders() });
      if (!res.ok) {
        if (res.status === 401) showPinModal();
        throw new Error(await readError(res));
      }
      const blob = await res.blob();
      downloadBlob(name.split("/").pop() || "fichier", blob, blob.type || "application/octet-stream");
    } catch (error) {
      jsonError(error);
    }
  }

  async function uploadToWorkspace(file) {
    const name = file.name;
    const send = (overwrite) => fetch(`/api/files/upload?name=${encodeURIComponent(name)}&overwrite=${overwrite ? "true" : "false"}`, {
      method: "POST", headers: pinHeaders(), body: file,
    });
    try {
      let res = await send(false);
      if (res.status === 409) {
        if (!window.confirm(`« ${name} » existe déjà. Remplacer ?`)) return;
        res = await send(true);
      }
      if (!res.ok) throw new Error(await readError(res));
      toast(`« ${name} » importé.`, "ok");
    } catch (error) {
      jsonError(error);
    }
  }

  async function saveChatToWorkspace() {
    const convo = currentConvo();
    if (!convo || !convo.messages.length) { toast("Aucune conversation à exporter.", "warn"); return; }
    const markdown = convoMarkdown(convo);
    const date = new Date().toISOString().slice(0, 10);
    const base = `chat-${slug(convo.title || "conversation")}-${date}.md`;
    try {
      let name = base;
      try {
        await api("/api/files/save", { method: "POST", json: { name, content: markdown, overwrite: false } });
      } catch (error) {
        if (error.status !== 409) throw error;
        name = base.replace(/\.md$/, `-${Date.now().toString().slice(-5)}.md`);
        await api("/api/files/save", { method: "POST", json: { name, content: markdown, overwrite: false } });
      }
      toast(`Enregistré dans l'espace de travail : ${name}`, "ok", 5000);
      openPanel("files");
      loadFiles();
    } catch (error) {
      jsonError(error);
    }
  }

  /* ---------------- logs ---------------- */

  async function loadLogs(reset = false) {
    if (state.logsLoading) return;
    if (reset) { state.logsSince = 0; state.logLines = []; renderLogs(); }
    state.logsLoading = true;
    try {
      const data = await api(`/api/logs?since=${state.logsSince}&limit=300`);
      if (reset && state.logLines.length === 0) state.logLines = [];
      for (const item of data.lines || []) state.logLines.push(item.line);
      if (state.logLines.length > 1200) state.logLines = state.logLines.slice(-1200);
      state.logsSince = data.last || state.logsSince;
      renderLogs();
    } catch (error) {
      if ($("#logView")) $("#logView").textContent = error.message;
    } finally {
      state.logsLoading = false;
    }
  }

  function renderLogs() {
    const view = $("#logView");
    if (!view) return;
    const follow = $("#logsFollow").checked;
    view.textContent = state.logLines.length ? state.logLines.join("\n") : "Aucun journal pour le moment.";
    if (follow) view.scrollTop = view.scrollHeight;
  }

  /* ---------------- stats ---------------- */

  async function loadStats() {
    try {
      const stats = await api("/api/stats");
      state.stats = stats;
      renderAboutStats();
    } catch { /* ignore */ }
  }

  function renderAboutStats() {
    const box = $("#aboutStats");
    if (!box) return;
    const stats = state.stats;
    if (!stats) { box.innerHTML = `<div class="emptyState">Chargement…</div>`; return; }
    const last = stats.last || {};
    const counters = stats.counters || {};
    const engine = stats.engine || {};
    const system = stats.system || {};
    box.innerHTML = `
      <div class="statBox"><small>Débit</small><strong>${last.tok_s ? fmtNum(last.tok_s) : "—"}</strong><span>tok/s</span></div>
      <div class="statBox"><small>TTFT</small><strong>${last.ttft_s ? fmtNum(last.ttft_s) : "—"}</strong><span>secondes</span></div>
      <div class="statBox"><small>RAM moteur</small><strong>${engine.ram_mb ? fmtNum(engine.ram_mb) : "—"}</strong><span>Mo</span></div>
      <div class="statBox"><small>Tokens générés</small><strong>${fmtNum(counters.completion_tokens)}</strong><span>${fmtNum(counters.requests)} requêtes</span></div>
      <div class="statBox"><small>CPU système</small><strong>${fmtNum(system.cpu)}</strong><span>%</span></div>
      <div class="statBox"><small>RAM système</small><strong>${fmtNum(system.ram_percent)}</strong><span>% · ${fmtNum(system.ram_used_gb)} / ${fmtNum(system.ram_total_gb)} Go</span></div>`;

    const systemList = $("#aboutSystem");
    if (systemList && state.info) {
      const rows = [
        ["Version", state.info.version],
        ["Plateforme", state.info.platform],
        ["Processeurs logiques", state.info.cpu_count],
        ["RAM", `${fmtNum(state.info.ram_total_gb)} Go`],
        ["Modèles", state.info.models_dir],
        ["Workspace", state.info.workspace],
        ["Port web", state.info.port],
        ["Port moteur", state.info.engine_port],
        ["Uptime", `${Math.floor((stats.uptime_s || 0) / 60)} min`],
      ];
      systemList.innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
    }

    const lanList = $("#lanList");
    if (lanList && state.info) {
      const urls = state.info.lan_urls || [];
      lanList.innerHTML = urls.length ? urls.map((url) => `<div class="lanItem">
        <svg><use href="#i-wifi"/></svg><code>${esc(url)}</code>
        <button class="iconBtn" data-copy-url="${esc(url)}" title="Copier" style="width:28px;height:28px"><svg><use href="#i-copy"/></svg></button>
      </div>`).join("") : `<div class="emptyState">Aucune interface réseau détectée.</div>`;
    }
  }

  /* ---------------- export / import ---------------- */

  function convoMarkdown(convo) {
    const lines = [`# ${convo.title || "Conversation"}`, "", `_${new Date(convo.createdAt).toLocaleString("fr-FR")} · ${modelBy(convo.model)?.label || convo.model || "modèle local"}_`, ""];
    for (const msg of convo.messages) {
      if (msg.role === "user") {
        lines.push("## Vous", "", msg.content || "_(sans texte)_", "");
        if (msg.images?.length) lines.push(`_${msg.images.length} image${msg.images.length > 1 ? "s" : ""} jointe${msg.images.length > 1 ? "s" : ""}_`, "");
        if (msg.files?.length) lines.push(`_Fichiers : ${msg.files.map((f) => f.name).join(", ")}_`, "");
      } else {
        if (msg.reasoning) lines.push("<details><summary>Réflexion</summary>", "", msg.reasoning, "", "</details>", "");
        lines.push("## Assistant", "", msg.content || "_(réponse vide)_", "");
        if (msg.meta?.tok_s) lines.push(`_${fmtNum(msg.meta.tokens)} jetons · ${fmtNum(msg.meta.tok_s)} tok/s_`, "");
      }
    }
    return lines.join("\n");
  }

  function exportAll() {
    const payload = {
      app: "Local Chat",
      version: state.info?.version || "1.2.0",
      exportedAt: new Date().toISOString(),
      conversations: state.convos,
    };
    downloadBlob(`localchat-${new Date().toISOString().slice(0, 10)}.json`, JSON.stringify(payload, null, 2), "application/json");
    toast("Conversations exportées.", "ok");
  }

  async function importAll(file) {
    try {
      const raw = JSON.parse(await file.text());
      const incoming = Array.isArray(raw) ? raw : raw.conversations;
      if (!Array.isArray(incoming)) throw new Error("Format de fichier non reconnu.");
      const imported = [];
      for (const item of incoming) {
        if (!item || !Array.isArray(item.messages)) continue;
        const convo = {
          id: state.convos.some((c) => c.id === item.id) ? uid() : String(item.id || uid()),
          title: String(item.title || "Conversation importée"),
          createdAt: item.createdAt || Date.now(),
          updatedAt: item.updatedAt || Date.now(),
          model: String(item.model || ""),
          messages: item.messages.filter((m) => m && (m.role === "user" || m.role === "assistant")).map((m) => ({
            id: uid(),
            role: m.role,
            content: String(m.content || ""),
            reasoning: String(m.reasoning || ""),
            images: Array.isArray(m.images) ? m.images.filter((u) => typeof u === "string") : [],
            files: Array.isArray(m.files) ? m.files : [],
            meta: m.meta || {},
            ts: m.ts || Date.now(),
            stopped: !!m.stopped,
            error: !!m.error,
          })),
        };
        if (convo.messages.length) { state.convos.unshift(convo); imported.push(convo); }
      }
      saveConvos(true);
      renderConversations();
      await importServerConversations(imported);
      if (imported.length) {
        const first = state.convos.find((c) => c.messages.length);
        if (first) selectConversation(first.id);
        toast(`${imported.length} conversation${imported.length > 1 ? "s" : ""} importée${imported.length > 1 ? "s" : ""}.`, "ok");
      } else {
        toast("Aucune conversation valide dans ce fichier.", "warn");
      }
    } catch (error) {
      jsonError(error);
    }
  }

  /* ---------------- api docs ---------------- */

  function renderApiDocs() {
    const base = location.origin;
    const engine = `http://127.0.0.1:${state.info?.engine_port || 8900}`;
    const set = (selector, text) => {
      const el = $(selector);
      if (el) el.textContent = text;
    };
    set("#apiBase", base);
    set("#apiEngine", engine);
    const active = state.status?.active || {};
    const activeModel = modelBy(active.model);
    set("#apiModel", activeModel ? `${activeModel.label} (${active.model})` : "Aucun modèle chargé");
    set("#apiAuth", state.info?.pin_required ? "PIN requis — en-tête X-PIN" : "Aucune — réseau local");

    const pinLine = state.info?.pin_required ? ['  -H "X-PIN: ton_pin" \\'] : [];
    set("#apiCurlApp", [
      `curl -N ${base}/api/chat \\`,
      '  -H "Content-Type: application/json" \\',
      ...pinLine,
      '  -d \'{"messages":[{"role":"user","content":"Bonjour"}],"stream":true}\'',
    ].join("\n"));

    set("#apiCurlEngine", [
      `curl ${engine}/v1/chat/completions \\`,
      '  -H "Content-Type: application/json" \\',
      '  -d \'{"model":"local","messages":[{"role":"user","content":"Bonjour"}],"stream":false}\'',
    ].join("\n"));
  }

  /* ---------------- agent (Aider) ---------------- */

  function agentLogLine(text, kind = "") {
    const box = $("#agentLog");
    if (!box) return;
    const line = kind === "error" ? `ERREUR: ${text}` : String(text || "");
    if (!line.trim()) return;
    if (!state.agent.log.length) box.textContent = "";
    state.agent.log.push(line);
    if (state.agent.log.length > 800) state.agent.log.shift();
    const follow = box.scrollTop + box.clientHeight >= box.scrollHeight - 28;
    box.textContent = state.agent.log.join("\n");
    if (follow) box.scrollTop = box.scrollHeight;
  }

  function setAgentRunning(running) {
    state.agent.running = !!running;
    const run = $("#agentRun");
    const stop = $("#agentStop");
    if (run) run.disabled = !!running;
    if (stop) stop.disabled = !running;
    setDot($("#agentDot"), running ? "ready" : "");
    const label = $("#agentState");
    if (label) label.textContent = running ? "En cours…" : "Prêt";
  }

  function relativeWorkspacePath(path) {
    let value = String(path || "").replace(/\\/g, "/").trim();
    if (!value) return "";
    const root = String(state.info?.workspace || "").replace(/\\/g, "/").replace(/\/+$/, "");
    if (root && value.startsWith(`${root}/`)) value = value.slice(root.length + 1);
    return value.replace(/^\.?\//, "");
  }

  function renderAgentChanges(changed, diff = "") {
    const card = $("#agentChangesCard");
    const list = $("#agentFiles");
    const pre = $("#agentDiff");
    if (!card || !list || !pre) return;
    list.innerHTML = "";
    if (!Array.isArray(changed) || !changed.length) {
      card.hidden = true;
      pre.hidden = true;
      return;
    }
    card.hidden = false;
    changed.forEach((item) => {
      const row = document.createElement("div");
      row.className = "agentFile";
      const status = document.createElement("span");
      const code = String(item.status || "M").toUpperCase();
      status.className = "agentStatus" + (code.startsWith("A") ? " add" : code.startsWith("D") ? " del" : "");
      status.textContent = code;
      const path = document.createElement("span");
      path.className = "agentPath";
      path.textContent = item.path || "";
      const filePath = relativeWorkspacePath(item.path);
      if (filePath && !code.startsWith("D")) {
        row.dataset.agentFile = filePath;
        row.classList.add("clickable");
        row.style.cursor = "pointer";
        row.tabIndex = 0;
        row.setAttribute("role", "button");
        row.title = `Ouvrir ${filePath}`;
      }
      row.append(status, path);
      list.append(row);
    });
    pre.textContent = diff || "";
    pre.hidden = !diff;
  }

  function handleAgentEvent(raw) {
    for (const line of String(raw || "").split(/\r?\n/)) {
      if (!line.startsWith("data:")) continue;
      const payload = line.slice(5).trim();
      if (!payload || payload === "[DONE]") continue;
      let event;
      try { event = JSON.parse(payload); } catch { continue; }
      if (event.type === "log") {
        agentLogLine(event.text);
      } else if (event.type === "error") {
        agentLogLine(event.message || "Erreur inconnue.", "error");
      } else if (event.type === "done") {
        renderAgentChanges(event.changed, event.diff);
        if (event.stopped) agentLogLine("Tâche arrêtée.");
        else if (event.exit) agentLogLine(`Aider s'est arrêté avec le code ${event.exit}.`, "error");
        else agentLogLine(`Terminé en ${event.seconds ?? "?"} s.`);
        loadFiles();
      }
    }
  }

  async function refreshAgentStatus() {
    try {
      const st = await api("/api/agent/status");
      setAgentRunning(st.running);
      const model = $("#agentModel");
      if (model && st.model) model.textContent = `Modèle : ${modelBy(st.model)?.label || st.model}`;
      if (st.running) {
        const label = $("#agentState");
        if (label) label.textContent = `En cours (${Math.round(st.seconds || 0)} s)`;
      }
      if (Array.isArray(st.lines) && st.lines.length && !state.agent.log.length) {
        state.agent.log = st.lines.slice(-800);
        const box = $("#agentLog");
        if (box) {
          box.textContent = state.agent.log.join("\n");
          box.scrollTop = box.scrollHeight;
        }
      }
      if (Array.isArray(st.changed) && st.changed.length) renderAgentChanges(st.changed);
    } catch { /* agent indisponible */ }
  }

  async function startAgent() {
    const prompt = ($("#agentPrompt")?.value || "").trim();
    if (!prompt) { toast("Écris une tâche.", "warn"); return; }
    if (state.agent.running) return;
    if (!state.status?.ready) { toast("Charge d'abord un modèle.", "warn"); return; }
    const controller = new AbortController();
    state.agent.controller = controller;
    state.agent.log = [];
    $("#agentLog").textContent = "Démarrage d'Aider…";
    renderAgentChanges([], "");
    setAgentRunning(true);
    try {
      const response = await fetch("/api/agent", {
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/json" }, pinHeaders()),
        body: JSON.stringify({ prompt }),
        signal: controller.signal,
      });
      if (!response.ok) throw new Error(await readError(response));
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index;
        while ((index = buffer.indexOf("\n\n")) >= 0) {
          const chunk = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          handleAgentEvent(chunk);
        }
      }
      if (buffer.trim()) handleAgentEvent(buffer);
    } catch (error) {
      if (error.name !== "AbortError") agentLogLine(error.message, "error");
    } finally {
      state.agent.controller = null;
      setAgentRunning(false);
      loadFiles();
      refreshAgentStatus();
    }
  }

  async function stopAgent() {
    try {
      await api("/api/agent/stop", { method: "POST" });
    } catch (error) {
      toast(error.message, "warn");
    }
    if (state.agent.controller) state.agent.controller.abort();
    setAgentRunning(false);
    agentLogLine("Arrêt demandé.");
  }

  function clearAgent() {
    state.agent.log = [];
    state.agent.changes = [];
    $("#agentLog").textContent = "Aucune tâche.";
    renderAgentChanges([], "");
  }

  /* ---------------- panel ---------------- */

  function openPanel(tab = state.panelTab || "files") {
    state.panelTab = tab;
    const panel = $("#panel");
    panel.hidden = false;
    $$("#panelTabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $$(".pane").forEach((pane) => { pane.hidden = pane.dataset.pane !== tab; });
    if (window.innerWidth <= 1180) showScrim("panel");
    if (tab === "files") loadFiles();
    if (tab === "pdf") { updatePdfFileUi(); loadPdfStatus(); }
    if (tab === "agent") refreshAgentStatus();
    if (tab === "logs") loadLogs(true);
    if (tab === "api") renderApiDocs();
    if (tab === "settings") { syncSettingsForm(); loadFiles(); }
    if (tab === "about") loadStats();
  }

  function closePanel() {
    const panel = $("#panel");
    if (panel) panel.hidden = true;
    if (state.scrim === "panel") hideScrim();
  }

  function showScrim(target) {
    state.scrim = target;
    $("#scrim").classList.add("show");
  }

  function hideScrim() {
    state.scrim = "";
    $("#scrim").classList.remove("show");
  }

  function openSidebar() {
    $("#sidebar").classList.add("open");
    showScrim("sidebar");
  }

  function closeSidebar() {
    $("#sidebar").classList.remove("open");
    if (state.scrim === "sidebar") hideScrim();
  }

  function paletteCommands() {
    const order = ["auto", "dark", "light"];
    return [
      { id: "new-conversation", label: "Nouvelle conversation", keywords: "chat creer", run: () => newConversation(true) },
      { id: "search-conversations", label: "Rechercher dans les conversations", keywords: "filtre chercher", run: () => {
        const input = $("#conversationSearch");
        if (!input) { toast("Recherche indisponible.", "warn", 2200); return; }
        if (window.innerWidth <= 1180 && $("#sidebar")) openSidebar();
        setTimeout(() => { input.focus(); input.select(); }, 40);
      } },
      { id: "open-files", label: "Ouvrir Fichiers", keywords: "workspace panel", run: () => openPanel("files") },
      { id: "open-agent", label: "Ouvrir Agent", keywords: "aider code", run: () => openPanel("agent") },
      { id: "open-logs", label: "Ouvrir Journaux", keywords: "logs terminal", run: () => openPanel("logs") },
      { id: "open-api", label: "Ouvrir API", keywords: "docs curl", run: () => openPanel("api") },
      { id: "open-settings", label: "Ouvrir Réglages", keywords: "settings config", run: () => openPanel("settings") },
      { id: "load-model", label: "Charger le modèle sélectionné", keywords: "moteur demarrer", run: () => loadModel(state.ui.selectedModel) },
      { id: "unload-model", label: "Décharger le modèle", keywords: "moteur arreter", run: () => unloadModel() },
      { id: "toggle-theme", label: "Changer de thème", keywords: "clair sombre auto", run: () => {
        setTheme(order[(order.indexOf(state.ui.theme) + 1) % order.length]);
      } },
      { id: "export-conversations", label: "Exporter les conversations", keywords: "sauvegarde json", run: () => exportAll() },
      { id: "import-conversations", label: "Importer des conversations", keywords: "json restaurer", run: () => {
        const input = $("#importInput");
        if (input) input.click();
        else toast("Import indisponible.", "warn", 2200);
      } },
      { id: "create-folder", label: "Créer un dossier", keywords: "workspace repertoire", run: () => {
        if ($("#folderModal")) openFolderModal();
        else toast("Création de dossier indisponible.", "warn", 2200);
      } },
      { id: "focus-composer", label: "Aller au message", keywords: "ecrire input", run: () => {
        const input = $("#input");
        if (input) input.focus();
      } },
    ];
  }

  function filteredCommands(query) {
    const needle = String(query || "").trim().toLowerCase();
    const commands = paletteCommands();
    if (!needle) return commands;
    return commands.filter((command) =>
      command.label.toLowerCase().includes(needle) || String(command.keywords || "").toLowerCase().includes(needle));
  }

  function renderCommandPalette() {
    const list = $("#commandList");
    const empty = $("#commandEmpty");
    const input = $("#commandInput");
    const items = filteredCommands(input?.value || "");
    state.palette.items = items;
    if (state.palette.index >= items.length) state.palette.index = Math.max(0, items.length - 1);
    if (!list) return;
    list.innerHTML = items.map((command, index) => `<button type="button" class="commandItem ${index === state.palette.index ? "active" : ""}" data-command="${esc(command.id)}" role="option" aria-selected="${index === state.palette.index}">${esc(command.label)}</button>`).join("");
    if (empty) empty.hidden = !!items.length;
    const active = list.querySelector(".commandItem.active");
    if (active && active.scrollIntoView) active.scrollIntoView({ block: "nearest" });
  }

  function openCommandPalette() {
    const palette = $("#commandPalette");
    if (!palette) return false;
    const input = $("#commandInput");
    state.palette.index = 0;
    if (input) input.value = "";
    palette.hidden = false;
    renderCommandPalette();
    setTimeout(() => input?.focus(), 30);
    return true;
  }

  function closeCommandPalette() {
    const palette = $("#commandPalette");
    if (palette) palette.hidden = true;
  }

  function runCommand(id) {
    const command = paletteCommands().find((item) => item.id === id);
    closeCommandPalette();
    if (!command) return;
    try {
      const result = command.run();
      if (result && typeof result.catch === "function") result.catch((error) => jsonError(error));
    } catch (error) {
      jsonError(error);
    }
  }

  /* ---------------- events ---------------- */

  function bindEvents() {
    $("#newChatBtn").addEventListener("click", () => { closeSidebar(); newConversation(true); });
    $("#menuBtn").addEventListener("click", openSidebar);
    $("#sidebarClose").addEventListener("click", closeSidebar);
    $("#scrim").addEventListener("click", () => { closeSidebar(); if (window.innerWidth <= 1180) closePanel(); });
    $("#panelBtn").addEventListener("click", () => ($("#panel").hidden ? openPanel(state.panelTab) : closePanel()));
    $("#panelClose").addEventListener("click", closePanel);
    $("#panelTabs").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-tab]");
      if (button) openPanel(button.dataset.tab);
    });
    $$("[data-panel]").forEach((button) => {
      button.addEventListener("click", () => { closeSidebar(); openPanel(button.dataset.panel); });
    });

    const pdfInput = $("#pdfFileInput");
    if (pdfInput) pdfInput.addEventListener("change", (event) => { setPdfFile(event.target.files?.[0]); event.target.value = ""; });
    const pdfDrop = $("#pdfDrop");
    if (pdfDrop) {
      ["dragenter", "dragover"].forEach((name) => pdfDrop.addEventListener(name, (event) => {
        event.preventDefault();
        pdfDrop.classList.add("drag");
      }));
      ["dragleave", "dragend"].forEach((name) => pdfDrop.addEventListener(name, () => pdfDrop.classList.remove("drag")));
      pdfDrop.addEventListener("drop", (event) => {
        event.preventDefault();
        pdfDrop.classList.remove("drag");
        setPdfFile(event.dataTransfer?.files?.[0]);
      });
    }
    const pdfClear = $("#pdfClear");
    if (pdfClear) pdfClear.addEventListener("click", () => {
      if (state.pdf.busy) return;
      state.pdf.file = null;
      resetPdfResult();
      setPdfError("");
      updatePdfFileUi();
    });
    const pdfStart = $("#pdfStart");
    if (pdfStart) pdfStart.addEventListener("click", startPdfExtract);
    const pdfCancel = $("#pdfCancel");
    if (pdfCancel) pdfCancel.addEventListener("click", cancelPdfExtract);
    const pdfAttach = $("#pdfAttach");
    if (pdfAttach) pdfAttach.addEventListener("click", attachPdfToChat);
    const pdfCopy = $("#pdfCopy");
    if (pdfCopy) pdfCopy.addEventListener("click", copyPdfText);
    const pdfDownload = $("#pdfDownload");
    if (pdfDownload) pdfDownload.addEventListener("click", downloadPdfText);
    const pdfSave = $("#pdfSaveWorkspace");
    if (pdfSave) pdfSave.addEventListener("click", savePdfWorkspace);

    const agentRun = $("#agentRun");
    if (agentRun) agentRun.addEventListener("click", startAgent);
    const agentStop = $("#agentStop");
    if (agentStop) agentStop.addEventListener("click", stopAgent);
    const agentClear = $("#agentClear");
    if (agentClear) agentClear.addEventListener("click", clearAgent);
    const agentRefresh = $("#agentRefresh");
    if (agentRefresh) agentRefresh.addEventListener("click", refreshAgentStatus);
    const agentPrompt = $("#agentPrompt");
    if (agentPrompt) {
      agentPrompt.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
          event.preventDefault();
          startAgent();
        }
      });
    }
    const agentFiles = $("#agentFiles");
    if (agentFiles) {
      agentFiles.addEventListener("click", (event) => {
        const row = event.target.closest("[data-agent-file]");
        if (row) openFile(row.dataset.agentFile);
      });
      agentFiles.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        const row = event.target.closest("[data-agent-file]");
        if (!row) return;
        event.preventDefault();
        openFile(row.dataset.agentFile);
      });
    }

    const commandInput = $("#commandInput");
    if (commandInput) {
      commandInput.addEventListener("input", () => {
        state.palette.index = 0;
        renderCommandPalette();
      });
      commandInput.addEventListener("keydown", (event) => {
        if (event.key === "ArrowDown") {
          event.preventDefault();
          if (state.palette.items.length) {
            state.palette.index = (state.palette.index + 1) % state.palette.items.length;
            renderCommandPalette();
          }
        } else if (event.key === "ArrowUp") {
          event.preventDefault();
          if (state.palette.items.length) {
            state.palette.index = (state.palette.index - 1 + state.palette.items.length) % state.palette.items.length;
            renderCommandPalette();
          }
        } else if (event.key === "Enter") {
          event.preventDefault();
          const command = state.palette.items[state.palette.index];
          if (command) runCommand(command.id);
        }
      });
    }
    const commandList = $("#commandList");
    if (commandList) {
      commandList.addEventListener("click", (event) => {
        const item = event.target.closest("[data-command]");
        if (item) runCommand(item.dataset.command);
      });
      commandList.addEventListener("mousemove", (event) => {
        const item = event.target.closest("[data-command]");
        if (!item) return;
        const index = state.palette.items.findIndex((command) => command.id === item.dataset.command);
        if (index < 0 || index === state.palette.index) return;
        state.palette.index = index;
        renderCommandPalette();
      });
    }

    $("#themeBtn").addEventListener("click", () => {
      const order = ["auto", "dark", "light"];
      const next = order[(order.indexOf(state.ui.theme) + 1) % order.length];
      setTheme(next);
    });
    $("#themeSeg").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-theme-choice]");
      if (button) setTheme(button.dataset.themeChoice);
    });

    $("#loadBtn").addEventListener("click", toggleLoad);
    $("#settingsLoad").addEventListener("click", async () => {
      saveModelOptionsFromForm();
      await loadModel(state.ui.selectedModel);
    });
    $("#settingsUnload").addEventListener("click", unloadModel);
    $("#restartEngine").addEventListener("click", async () => {
      try {
        state.status = Object.assign({}, state.status, { loading: true });
        updateEngineUI();
        const st = await api("/api/restart", { method: "POST" });
        state.status = st;
        updateEngineUI();
        toast("Moteur redémarré.", "ok");
      } catch (error) { jsonError(error); }
    });
    $("#aboutUnload").addEventListener("click", unloadModel);

    $("#modelBtn").addEventListener("click", (event) => {
      event.stopPropagation();
      const menu = $("#modelMenu");
      menu.hidden = !menu.hidden;
      $("#modelBtn").setAttribute("aria-expanded", String(!menu.hidden));
      if (!menu.hidden) renderModelMenu();
    });
    $("#modelMenu").addEventListener("click", async (event) => {
      const action = event.target.closest("[data-menu-action]");
      if (action) {
        $("#modelMenu").hidden = true;
        $("#modelBtn").setAttribute("aria-expanded", "false");
        if (action.dataset.menuAction === "unload") await unloadModel();
        if (action.dataset.menuAction === "reload") await loadModel(state.status?.active?.model || state.ui.selectedModel);
        return;
      }
      const item = event.target.closest("[data-model]");
      if (!item) return;
      selectModel(item.dataset.model);
      $("#modelMenu").hidden = true;
      $("#modelBtn").setAttribute("aria-expanded", "false");
    });
    document.addEventListener("click", (event) => {
      if (!event.target.closest("#modelPicker")) {
        $("#modelMenu").hidden = true;
        $("#modelBtn").setAttribute("aria-expanded", "false");
      }
    });

    $("#convList").addEventListener("click", (event) => {
      const clearSearch = event.target.closest("[data-clear-search]");
      if (clearSearch) {
        state.searchQuery = "";
        const search = $("#conversationSearch");
        if (search) search.value = "";
        renderConversations();
        return;
      }
      const item = event.target.closest("[data-conv]");
      if (!item) return;
      const action = event.target.closest("[data-conv-action]");
      if (action) {
        event.stopPropagation();
        if (action.dataset.convAction === "rename") renameConversation(item.dataset.conv);
        if (action.dataset.convAction === "delete") deleteConversation(item.dataset.conv);
        return;
      }
      selectConversation(item.dataset.conv);
    });
    $("#convList").addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        const item = event.target.closest("[data-conv]");
        if (item) { event.preventDefault(); selectConversation(item.dataset.conv); }
      }
    });

    const conversationSearch = $("#conversationSearch");
    if (conversationSearch) {
      conversationSearch.value = state.searchQuery;
      conversationSearch.addEventListener("input", () => {
        state.searchQuery = conversationSearch.value;
        renderConversations();
      });
    }

    $("#welcome").addEventListener("click", (event) => {
      const modelCard = event.target.closest("[data-model]");
      if (modelCard) { selectModel(modelCard.dataset.model); return; }
      const pick = event.target.closest("[data-action='pick-image']");
      if (pick) { $("#imageInput").click(); return; }
      const prompt = event.target.closest("[data-prompt]");
      if (prompt) {
        $("#input").value = prompt.dataset.prompt;
        autosize();
        $("#input").focus();
        updateCtxMeter();
      }
    });

    $("#sendBtn").addEventListener("click", sendMessage);
    $("#input").addEventListener("input", () => { autosize(); updateCtxMeter(); });
    $("#input").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendMessage();
      }
    });
    $("#input").addEventListener("paste", (event) => {
      const files = Array.from(event.clipboardData?.files || []);
      if (files.length) { event.preventDefault(); addFiles(files); }
    });

    $("#attachBtn").addEventListener("click", () => $("#fileInput").click());
    $("#imageBtn").addEventListener("click", () => $("#imageInput").click());
    $("#fileInput").addEventListener("change", (event) => { addFiles(event.target.files); event.target.value = ""; });
    $("#imageInput").addEventListener("change", (event) => { addFiles(event.target.files); event.target.value = ""; });
    $("#attachments").addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove-attachment]");
      if (!button) return;
      state.attachments.splice(Number(button.dataset.removeAttachment), 1);
      renderAttachments();
    });
    const webBtn = $("#webBtn");
    if (webBtn) {
      webBtn.addEventListener("click", () => {
        state.ui.webSearch = !state.ui.webSearch;
        saveUi();
        updateComposerState();
        toast(state.ui.webSearch ? "Recherche web activée pour ce message." : "Recherche web désactivée.", "ok", 2200);
      });
    }
    const deepResearchBtn = $("#deepResearchBtn");
    if (deepResearchBtn) {
      deepResearchBtn.addEventListener("click", async () => {
        if (state.research?.running) {
          try {
            await fetch("/api/research/cancel", { method: "POST", headers: pinHeaders() });
            toast("Arrêt demandé…", "ok", 2000);
          } catch (err) {
            toast("Impossible d'arrêter la recherche.", "warn");
          }
          return;
        }
        const text = $("#input").value.trim();
        if (!text) {
          toast("Écris d'abord ta question d'enquête, puis clique sur Deep Research (mission, actions OSINT, dossier — 1 à 5 minutes).", "warn", 5000);
          return;
        }
        await startDeepResearch(text);
      });
    }
    const taskFlowBtn = $("#taskFlowBtn");
    if (taskFlowBtn) {
      taskFlowBtn.addEventListener("click", async () => {
        if (state.taskflow?.running) {
          try {
            await fetch("/api/tasks/cancel", { method: "POST", headers: pinHeaders() });
            toast("Arrêt demandé…", "ok", 2000);
          } catch (err) {
            toast("Impossible d'arrêter la tâche.", "warn");
          }
          return;
        }
        const text = $("#input").value.trim();
        if (!text) {
          toast("Écris d'abord ta grande tâche, puis clique sur Tâches (le modèle décide s'il la décompose).", "warn", 5500);
          return;
        }
        await startTaskFlow(text);
      });
    }
    $("#thinkingBtn").addEventListener("click", () => {
      const name = state.ui.selectedModel;
      if (!name) return;
      const opts = optionsFor(name);
      opts.disable_thinking = !opts.disable_thinking;
      state.modelOptions[name] = opts;
      saveModelOptions();
      updateComposerState();
      toast(opts.disable_thinking ? "Réflexion désactivée." : "Réflexion activée.", "ok", 2000);
    });

    const composer = $("#composer");
    composer.addEventListener("dragover", (event) => { event.preventDefault(); composer.classList.add("dragover"); });
    composer.addEventListener("dragleave", () => composer.classList.remove("dragover"));
    composer.addEventListener("drop", (event) => {
      event.preventDefault();
      composer.classList.remove("dragover");
      addFiles(event.dataTransfer.files);
    });

    $("#messages").addEventListener("click", async (event) => {
      const copyButton = event.target.closest(".codeCopy");
      if (copyButton) {
        const code = copyButton.closest(".codeBlock")?.querySelector("code")?.textContent || "";
        if (await copyText(code)) {
          copyButton.textContent = "Copié";
          toast("Code copié.", "ok", 1800);
          setTimeout(() => { copyButton.textContent = "Copier"; }, 1400);
        }
        return;
      }
      const action = event.target.closest("[data-act]");
      if (!action) return;
      const convo = currentConvo();
      const msg = convo?.messages.find((m) => m.id === action.dataset.msg);
      if (!msg) return;
      if (action.dataset.act === "copy") {
        if (await copyText(msg.content || "")) toast("Message copié.", "ok", 2200);
      }
      if (action.dataset.act === "regen") regenerateLast();
    });

    $("#scrollDown").addEventListener("click", () => scrollToBottom(true));
    $("#chat").addEventListener("scroll", () => {
      const button = $("#scrollDown");
      button.hidden = isNearBottom();
    });

    $("#setModel").addEventListener("change", (event) => selectModel(event.target.value));
    $("#setProjector").addEventListener("change", saveModelOptionsFromForm);
    ["setThreads", "setContext", "setFa", "setThinking"].forEach((id) => $(`#${id}`).addEventListener("change", saveModelOptionsFromForm));
    $("#setTemp").addEventListener("input", () => { $("#tempVal").textContent = fmtNum($("#setTemp").value); });
    $("#saveConfig").addEventListener("click", saveServerConfig);
    const saveWebSearch = $("#saveWebSearch");
    if (saveWebSearch) saveWebSearch.addEventListener("click", saveServerConfig);
    const testSearxngButton = $("#testSearxng");
    if (testSearxngButton) testSearxngButton.addEventListener("click", testSearxng);
    $("#savePin").addEventListener("click", savePin);
    $("#lockNow").addEventListener("click", lockNow);

    $("#filesRefresh").addEventListener("click", loadFiles);
    $("#filesUpload").addEventListener("click", () => $("#filesUploadInput").click());
    $("#filesUploadInput").addEventListener("change", async (event) => {
      for (const file of Array.from(event.target.files || [])) await uploadToWorkspace(file);
      event.target.value = "";
      loadFiles();
    });
    $("#filesNew").addEventListener("click", () => openFileEditor("", "", true));
    const newFolderBtn = $("#newFolderBtn");
    if (newFolderBtn) newFolderBtn.addEventListener("click", openFolderModal);
    const folderCreate = $("#folderCreate");
    if (folderCreate) folderCreate.addEventListener("click", (event) => { event.preventDefault(); createFolder(); });
    const folderCancel = $("#folderCancel");
    if (folderCancel) folderCancel.addEventListener("click", (event) => { event.preventDefault(); closeFolderModal(); });
    const folderName = $("#folderName");
    if (folderName) {
      folderName.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); createFolder(); }
      });
    }
    $("#saveChatFile").addEventListener("click", saveChatToWorkspace);
    $("#fileList").addEventListener("click", (event) => {
      const item = event.target.closest("[data-file]");
      if (!item) return;
      const name = item.dataset.file;
      const action = event.target.closest("[data-fact]");
      if (!action) { openFile(name); return; }
      if (action.dataset.fact === "open") openFile(name);
      if (action.dataset.fact === "download") downloadFile(name);
      if (action.dataset.fact === "delete") deleteFile(name);
    });
    $("#fileList").addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        const item = event.target.closest("[data-file]");
        if (item) { event.preventDefault(); openFile(item.dataset.file); }
      }
    });
    $("#fileModalClose").addEventListener("click", () => { $("#fileModal").hidden = true; });
    $("#fileModalSave").addEventListener("click", saveFileEditor);
    $("#fileModalDownload").addEventListener("click", () => {
      if (state.fileEditing?.name) downloadFile(state.fileEditing.name);
    });
    $("#fileModalDelete").addEventListener("click", async () => {
      if (!state.fileEditing?.name) return;
      const ok = await deleteFile(state.fileEditing.name);
      if (ok) $("#fileModal").hidden = true;
    });

    $("#logsRefresh").addEventListener("click", () => loadLogs(true));
    $("#logsCopy").addEventListener("click", async () => {
      if (await copyText(state.logLines.join("\n"))) toast("Journaux copiés.", "ok", 2200);
    });
    $("#logsClear").addEventListener("click", async () => {
      if (!window.confirm("Vider les journaux ?")) return;
      try {
        await api("/api/logs", { method: "DELETE" });
        state.logsSince = 0;
        state.logLines = [];
        renderLogs();
      } catch (error) { jsonError(error); }
    });
    $("#logsFollow").addEventListener("change", () => { if ($("#logsFollow").checked) renderLogs(); });

    $("#exportAll").addEventListener("click", exportAll);
    $("#importAll").addEventListener("click", () => $("#importInput").click());
    $("#importInput").addEventListener("change", async (event) => {
      const file = event.target.files?.[0];
      if (file) await importAll(file);
      event.target.value = "";
    });
    $("#exportCurrent").addEventListener("click", () => {
      const convo = currentConvo();
      if (!convo) { toast("Aucune conversation ouverte.", "warn"); return; }
      downloadBlob(`${slug(convo.title || "conversation")}.md`, convoMarkdown(convo), "text/markdown;charset=utf-8");
    });
    $("#clearAll").addEventListener("click", () => {
      if (!window.confirm("Effacer toutes les conversations de ce navigateur ? Cette action est définitive.")) return;
      const ids = state.convos.map((convo) => convo.id);
      state.convos = [];
      state.currentId = null;
      state.ui.currentId = null;
      saveUi();
      saveConvos(true);
      ids.forEach((id) => { deleteServerConversation(id); });
      renderConversations();
      showWelcome();
      toast("Conversations effacées.", "ok");
    });

    $("#lanBox").addEventListener("click", async () => {
      const url = $("#lanUrl")?.textContent;
      if (url && await copyText(url)) toast("Adresse copiée.", "ok", 2200);
    });
    $("#panelBody").addEventListener("click", async (event) => {
      const copyUrl = event.target.closest("[data-copy-url]");
      if (copyUrl) {
        if (await copyText(copyUrl.dataset.copyUrl)) toast("Adresse copiée.", "ok", 2200);
        return;
      }
      const copyTarget = event.target.closest("[data-copy-text-target]");
      if (copyTarget) {
        const el = document.getElementById(copyTarget.dataset.copyTextTarget);
        if (el && await copyText(el.textContent)) toast("Copié.", "ok", 2200);
        return;
      }
      const codeButton = event.target.closest("[data-copy-code]");
      if (codeButton) {
        const code = codeButton.closest(".apiCode")?.querySelector("code")?.textContent || "";
        if (await copyText(code)) {
          const label = codeButton.textContent;
          codeButton.textContent = "Copié";
          setTimeout(() => { codeButton.textContent = label; }, 1400);
        }
      }
    });

    $("#pinForm").addEventListener("submit", submitPin);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        const palette = $("#commandPalette");
        const folderModal = $("#folderModal");
        if (palette && !palette.hidden) {
          closeCommandPalette();
          event.preventDefault();
          return;
        }
        if (folderModal && !folderModal.hidden) {
          closeFolderModal();
          event.preventDefault();
          return;
        }
        $("#modelMenu").hidden = true;
        $("#modelBtn").setAttribute("aria-expanded", "false");
        closeSidebar();
        if (!$("#fileModal").hidden) $("#fileModal").hidden = true;
        else if (window.innerWidth <= 1180) closePanel();
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (!openCommandPalette()) newConversation(true);
      }
      if ((event.ctrlKey || event.metaKey) && event.key === ",") {
        event.preventDefault();
        openPanel("settings");
      }
    });

    window.matchMedia("(prefers-color-scheme: light)").addEventListener?.("change", () => {
      if (state.ui.theme === "auto") applyTheme();
    });

    window.addEventListener("beforeunload", (event) => {
      saveConvos(true);
      if (state.streaming) {
        event.preventDefault();
        event.returnValue = "";
      }
    });
  }

  function setTheme(theme) {
    state.ui.theme = theme;
    saveUi();
    applyTheme();
  }

  function isNearBottom() {
    const chat = $("#chat");
    if (!chat) return true;
    return chat.scrollHeight - chat.scrollTop - chat.clientHeight < 140;
  }

  function scrollToBottom(smooth = false) {
    const chat = $("#chat");
    if (!chat) return;
    chat.scrollTo({ top: chat.scrollHeight, behavior: smooth ? "smooth" : "auto" });
    $("#scrollDown").hidden = true;
  }

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    if (location.protocol === "file:") return;
    navigator.serviceWorker.register("/sw.js").catch(() => { /* PWA non critique */ });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
