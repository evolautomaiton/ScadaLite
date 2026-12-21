/* scada-lite — accesso remoto: pagine del progetto ridisegnate nel browser.
 *
 * Il server decide tutto ciò che conta per la sicurezza (chi può comandare, quale tag scrive un
 * oggetto, con quali parametri si apre una pop-up): qui si disegna e si inoltrano le azioni
 * dell'utente come «pagina/pop-up, oggetto, azione». Nessuno script inline (CSP), gli stili si
 * impostano solo tramite CSSOM.
 */
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const STALE = "#6c757d", MUTED = "#8a949e", TEXT = "#e6e6e6";
  const PARAM_RE = /\{(?!(?:value|unit)\})([A-Za-z_][A-Za-z0-9_]*)\}/g;
  const SVGNS = "http://www.w3.org/2000/svg";
  const ACTIVITY_MS = 60000;

  const state = {
    csrf: "", user: "", role: "", ws: null, project: null, pages: {}, tags: {}, macros: {}, recipes: {},
    values: {}, alarms: [], page: "", views: [], popups: {}, runs: new Set(), pending: {}, quiet: new Set(), nextId: 1,
    lastActivity: 0, activitySent: 0, retry: 0, closedByServer: false, blinkOn: true, clockOffset: 0,
  };

  // ---- utilità ----------------------------------------------------------------------------------
  function el(tag, cls, parent) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (parent) parent.appendChild(node);
    return node;
  }
  function svg(tag, attrs, parent) {
    const node = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) node.setAttribute(k, v);
    if (parent) parent.appendChild(node);
    return node;
  }
  function num(raw) {
    if (typeof raw === "boolean") return raw ? 1 : 0;
    if (raw === null || raw === undefined || raw === "") return null;
    const n = typeof raw === "number" ? raw : parseFloat(String(raw).trim().replace(",", "."));
    return Number.isFinite(n) ? n : null;
  }
  function fmt(value, decimals) {
    if (typeof value === "boolean") value = value ? 1 : 0;
    if (typeof value !== "number") return value === null || value === undefined ? "—" : String(value);
    const d = Math.max(0, Math.min(10, decimals | 0));
    return value.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function substitute(obj, params) {
    if (!params || !Object.keys(params).length) return obj;
    if (typeof obj === "string") return obj.replace(PARAM_RE, (m, name) => (name in params ? params[name] : m));
    if (Array.isArray(obj)) return obj.map((x) => substitute(x, params));
    if (obj && typeof obj === "object") {
      const out = {};
      for (const [k, v] of Object.entries(obj)) out[k] = substitute(v, params);
      return out;
    }
    return obj;
  }
  function prop(spec, key, fallback) {
    const v = spec.props ? spec.props[key] : undefined;
    return v === undefined || v === null || v === "" ? fallback : cssColor(v);
  }
  // i colori semitrasparenti del progetto sono nel formato Qt #AARRGGBB: il browser vuole rgba()
  function cssColor(v) {
    const m = typeof v === "string" && /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(v);
    if (!m) return v;
    const [a, r, g, b] = m.slice(1).map((h) => parseInt(h, 16));
    return `rgba(${r},${g},${b},${+(a / 255).toFixed(3)})`;
  }
  function tagValue(name) { return name ? state.values[name] : undefined; }
  function isStale(name) { const v = tagValue(name); return !v || !v[1]; }
  function good(name) { const v = tagValue(name); return v && v[1] ? v[0] : null; }
  function unitOf(spec) {
    const u = spec.props && spec.props.unit;
    if (u !== undefined && u !== null) return String(u);
    return spec.tag && state.tags[spec.tag] ? state.tags[spec.tag].unit || "" : "";
  }
  function caption(spec) { return spec.label || spec.tag || ""; }
  function condition(name, when) {
    const v = tagValue(name);
    if (!v || !v[1] || v[0] === null) return null;
    return Boolean(v[0]) === Boolean(when);
  }
  function fileUrl(name) { return "/api/file?f=" + encodeURIComponent(name); }
  function canWrite() { return state.role === "operatore"; }

  function toast(text, error) {
    const node = el("div", "toast" + (error ? " error" : ""), $("toasts"));
    node.textContent = text;
    setTimeout(() => node.remove(), error ? 7000 : 4000);
  }
  function confirmDialog(text) {
    return new Promise((resolve) => {
      $("dialog-text").textContent = text;
      $("dialog").classList.remove("hidden");
      const done = (answer) => {
        $("dialog").classList.add("hidden");
        $("dialog-yes").onclick = $("dialog-no").onclick = null;
        resolve(answer);
      };
      $("dialog-yes").onclick = () => done(true);
      $("dialog-no").onclick = () => done(false);
      $("dialog-yes").focus();
    });
  }

  // ---- HTTP e sessione --------------------------------------------------------------------------
  async function api(path, body) {
    const options = { credentials: "same-origin", headers: {} };
    if (body !== undefined) {
      options.method = "POST";
      options.headers["Content-Type"] = "application/json";
      if (state.csrf) options.headers["X-CSRF-Token"] = state.csrf;
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    let data = {};
    try { data = await response.json(); } catch (e) { /* risposta non JSON */ }
    return { status: response.status, data };
  }

  function showLogin(reason) {
    closeSocket();
    state.csrf = "";
    $("app").classList.add("hidden");
    $("login").classList.remove("hidden");
    $("login-reason").textContent = reason || "";
    $("login-password").value = "";
    $("login-code").value = "";
    $("login-error").textContent = "";
    ($("login-user").value ? $("login-password") : $("login-user")).focus();
  }

  async function startSession(data) {
    state.csrf = data.csrf;
    state.user = data.user;
    state.role = data.role;
    $("login").classList.add("hidden");
    $("app").classList.remove("hidden");
    $("user-label").textContent = `${data.user} · ${data.role}`;
    state.lastActivity = Date.now();
    connect();
  }

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("login-submit");
    button.disabled = true;
    $("login-error").textContent = "";
    try {
      const { status, data } = await api("/api/login", {
        user: $("login-user").value.trim(),
        password: $("login-password").value,
        code: $("login-code").value.replace(/\s/g, ""),
      });
      if (status === 200) {
        $("login-password").value = "";
        await startSession(data);
      } else {
        $("login-error").textContent = data.error || "Accesso non riuscito";
        $("login-code").value = "";
        $("login-code").focus();
      }
    } catch (e) {
      $("login-error").textContent = "Servizio non raggiungibile";
    } finally {
      button.disabled = false;
    }
  });

  $("logout").addEventListener("click", async () => {
    state.closedByServer = true;
    try { await api("/api/logout", {}); } catch (e) { /* comunque fuori */ }
    showLogin("Sei uscito.");
  });

  // attività dell'utente (non i dati che arrivano): tiene viva la sessione
  for (const name of ["pointerdown", "keydown", "wheel", "touchstart"]) {
    window.addEventListener(name, () => {
      state.lastActivity = Date.now();
      if (state.ws && state.ws.readyState === 1 && Date.now() - state.activitySent > ACTIVITY_MS) {
        state.activitySent = Date.now();
        state.ws.send(JSON.stringify({ type: "activity" }));
      }
    }, { passive: true, capture: true });
  }

  // ---- WebSocket ---------------------------------------------------------------------------------
  function closeSocket() {
    if (state.ws) {
      state.ws.onclose = null;
      try { state.ws.close(); } catch (e) { /* già chiuso */ }
      state.ws = null;
    }
    for (const id of Object.keys(state.popups)) removePopup(id, false);
  }

  function setConn(kind) {
    const node = $("conn-state");
    node.className = "conn " + kind;
    node.title = kind === "ok" ? "Collegato" : kind === "bad" ? "Collegamento interrotto: nuovo tentativo…" : "Collegamento…";
  }

  function connect() {
    closeSocket();
    state.closedByServer = false;
    setConn("");
    const ws = new WebSocket(`wss://${location.host}/ws`);
    state.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ type: "hello", csrf: state.csrf }));
    ws.onmessage = (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch (e) { return; }
      handle(msg);
    };
    ws.onclose = async (event) => {
      state.ws = null;
      for (const id of Object.keys(state.popups)) removePopup(id, false);
      if (state.closedByServer || event.code === 4401 || event.code === 4403) {
        showLogin(event.reason || "Sessione terminata: accedi di nuovo.");
        return;
      }
      setConn("bad");
      const delay = Math.min(30000, 1000 * 2 ** Math.min(state.retry++, 5));
      setTimeout(async () => {
        try {
          const { status, data } = await api("/api/session");
          if (status === 200) { state.csrf = data.csrf; connect(); }
          else showLogin("Sessione scaduta: accedi di nuovo.");
        } catch (e) {
          ws.onclose({ code: 1006 });
        }
      }, delay);
    };
  }

  function send(command, quiet) {   // quiet: nessun avviso se il comando è rifiutato
    return new Promise((resolve) => {
      if (!state.ws || state.ws.readyState !== 1) { if (!quiet) toast("Non collegato", true); resolve(false); return; }
      const id = state.nextId++;
      state.pending[id] = resolve;
      if (quiet) state.quiet.add(id);
      state.ws.send(JSON.stringify({ type: "command", id, ...command }));
      setTimeout(() => { if (state.pending[id]) { delete state.pending[id]; resolve(false); } }, 15000);
    });
  }

  // ora del server dell'impianto: i campioni portano la sua ora, quindi il trend la usa come «adesso»
  // anche se l'orologio del telefono o del PC remoto è diverso
  function serverNow() { return Date.now() / 1000 + state.clockOffset; }

  function handle(msg) {
    if (typeof msg.now === "number") state.clockOffset = msg.now - Date.now() / 1000;
    switch (msg.type) {
      case "init":
        state.retry = 0;
        setConn("ok");
        state.user = msg.user;
        state.role = msg.role;
        $("user-label").textContent = `${msg.user} · ${msg.role}`;
        state.values = msg.values || {};
        loadProject(msg.project);
        setAlarms(msg.alarms || []);
        break;
      case "values":
        Object.assign(state.values, msg.values);
        refresh(Object.keys(msg.values));
        break;
      case "alarms":
        setAlarms(msg.alarms);
        break;
      case "navigate":
        showPage(msg.page);
        break;
      case "popup_open":
        openPopup(msg);
        break;
      case "popup_close":
        removePopup(msg.id, false);
        break;
      case "runs":
        state.runs = new Set(msg.keys);
        refreshAll();
        break;
      case "message":
        toast(msg.text, msg.error);
        break;
      case "result": {
        const resolve = state.pending[msg.id];
        delete state.pending[msg.id];
        const quiet = state.quiet.delete(msg.id);
        if (!msg.ok && !quiet) toast(msg.error || "Comando rifiutato", true);
        if (resolve) resolve(msg.ok ? msg : false);   // la risposta (vera) porta gli eventuali dati
        break;
      }
      case "logout":
        state.closedByServer = true;
        showLogin(msg.reason);
        break;
      default:
        break;
    }
  }

  // ---- progetto e pagine ----------------------------------------------------------------------
  function loadProject(project) {
    state.project = project;
    state.tags = project.tags || {};
    state.macros = project.macros || {};
    state.recipes = project.recipes || {};
    state.pages = {};
    for (const page of project.pages) state.pages[page.id] = page;
    $("lock-all").classList.toggle("hidden", !project.pages.some((p) => p.protected));
    $("project-name").textContent = project.name || "scada-lite";
    document.title = `${project.name || "scada-lite"} — accesso remoto`;
    const select = $("page-select");
    select.textContent = "";
    for (const page of project.pages.filter((p) => !p.popup)) {
      const option = el("option", "", select);
      option.value = page.id;
      option.textContent = page.protected ? `🔒 ${page.title}` : page.title;
    }
    const remembered = sessionStorage.getItem("page");
    const first = project.pages.find((p) => !p.popup);
    showPage(state.pages[state.page] && !state.pages[state.page].popup ? state.page
      : state.pages[remembered] && !state.pages[remembered].popup ? remembered : first ? first.id : "");
  }

  $("page-select").addEventListener("change", (event) => showPage(event.target.value));

  // ---- pagine protette: il server manda gli oggetti solo dopo la password ----------------------
  function lockedCopy(page) { return { ...page, widgets: [], background_image: "", locked: true }; }

  function leavePage(id) {   // il server conta da qui i minuti di sblocco; qui si dimenticano gli oggetti
    const page = state.pages[id];
    if (!page || !page.protected || page.locked) return;
    state.pages[id] = lockedCopy(page);
    send({ action: "page_left", page: id }, true);
  }

  function lockPanel(parent, pageId, title, onUnlock, onCancel) {
    const box = el("div", "lock-box", parent);
    el("div", "lock-title", box).textContent = `🔒 ${title}`;
    el("div", "lock-hint", box).textContent = "Inserire la password per aprire la pagina";
    const input = el("input", "lock-input", box);
    input.type = "password";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "Password della pagina");
    const pad = el("div", "lock-pad", box);
    for (const key of ["7", "8", "9", "4", "5", "6", "1", "2", "3", "C", "0", "⌫"]) {
      const b = el("button", "lock-key", pad);
      b.type = "button";
      b.textContent = key;
      b.addEventListener("click", () => {
        input.value = key === "C" ? "" : key === "⌫" ? input.value.slice(0, -1) : input.value + key;
        input.focus();
      });
    }
    const buttons = el("div", "lock-buttons", box);
    if (onCancel) {
      const cancel = el("button", "secondary", buttons);
      cancel.type = "button";
      cancel.textContent = "Annulla";
      cancel.addEventListener("click", onCancel);
    }
    const ok = el("button", "", buttons);
    ok.type = "button";
    ok.textContent = "Sblocca";
    const error = el("div", "lock-error", box);
    error.setAttribute("role", "alert");
    const submit = async () => {
      if (!input.value) return;
      ok.disabled = true;
      const result = await send({ action: "unlock", page: pageId, password: input.value }, true);
      ok.disabled = false;
      input.value = "";
      if (result && result.page) onUnlock(result.page);
      else { error.textContent = result === false ? "Password errata o troppi tentativi: riprovare" : ""; input.focus(); }
    };
    ok.addEventListener("click", submit);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); if (e.key === "Escape" && onCancel) onCancel(); });
    setTimeout(() => input.focus(), 0);
    return box;
  }

  async function unlockSilently(id) {   // ancora sbloccata sul server (minuti dopo l'uscita, progetto ricaricato)?
    const result = await send({ action: "unlock", page: id, password: "" }, true);
    if (result && result.page) { state.pages[id] = result.page; return true; }
    return false;
  }

  function showLock(id) {
    const page = state.pages[id];
    const container = $("page");
    container.textContent = "";
    container.style.background = "transparent";
    container.style.backgroundImage = "none";
    const overlay = el("div", "lock-overlay", $("viewport"));
    lockPanel(overlay, id, page.title, (unlocked) => {
      state.pages[id] = unlocked;
      if (state.page === id) showPage(id);
    }, null);
  }

  $("lock-all").addEventListener("click", async () => {
    await send({ action: "lock_all" }, true);
    for (const id of Object.keys(state.pages)) if (state.pages[id].protected) state.pages[id] = lockedCopy(state.pages[id]);
    for (const [pid, popup] of Object.entries(state.popups)) if (state.pages[popup.page] && state.pages[popup.page].protected) removePopup(pid, true);
    if (state.page) showPage(state.page);
    toast("Pagine protette bloccate", false);
  });

  async function showPage(id) {
    let page = state.pages[id];
    if (!page || page.popup) return;
    if (state.page && state.page !== id) leavePage(state.page);
    for (const overlay of document.querySelectorAll(".lock-overlay")) overlay.remove();
    if (page.locked) {
      state.page = id;
      $("page-select").value = id;
      for (const view of state.views.filter((v) => !v.popup)) view.destroy();
      state.views = state.views.filter((v) => v.popup);
      if (!(await unlockSilently(id))) { if (state.page === id) showLock(id); return; }
      if (state.page !== id) return;
      page = state.pages[id];
    }
    state.page = id;
    sessionStorage.setItem("page", id);
    $("page-select").value = id;
    const container = $("page");
    for (const view of state.views.filter((v) => !v.popup)) view.destroy();
    state.views = state.views.filter((v) => v.popup);
    container.textContent = "";
    paintPageBackground(container, page);
    for (const spec of page.widgets) {
      const view = makeView(spec, { page: id, popup: null, params: {} }, container);
      if (view) state.views.push(view);
    }
    fit();
    refreshAll();
  }

  function paintPageBackground(container, page) {
    container.style.width = page.width + "px";
    container.style.height = page.height + "px";
    container.style.background = page.background || "#1b2026";
    if (page.background_image) {
      container.style.backgroundImage = `url("${fileUrl(page.background_image)}")`;
      const fitMode = page.background_fit || "cover";
      container.style.backgroundRepeat = fitMode === "tile" ? "repeat" : "no-repeat";
      container.style.backgroundPosition = fitMode === "tile" ? "0 0" : "center";
      container.style.backgroundSize = { cover: "cover", contain: "contain", stretch: "100% 100%", center: "auto", tile: "auto" }[fitMode] || "cover";
    }
  }

  function fit() {
    const page = state.pages[state.page];
    if (!page) return;
    const viewport = $("viewport"), container = $("page");
    const mode = page.scale || "fit";
    const w = viewport.clientWidth, h = viewport.clientHeight;
    viewport.classList.toggle("scroll", mode === "none");
    if (mode === "none") {
      container.style.transform = "none";
      container.style.left = container.style.top = "0px";
    } else if (mode === "stretch") {
      container.style.transform = `scale(${w / page.width}, ${h / page.height})`;
      container.style.left = container.style.top = "0px";
    } else {
      const s = Math.min(w / page.width, h / page.height);
      container.style.transform = `scale(${s})`;
      container.style.left = Math.max(0, (w - page.width * s) / 2) + "px";
      container.style.top = Math.max(0, (h - page.height * s) / 2) + "px";
    }
    for (const view of state.views) if (view.resize) view.resize();
  }
  window.addEventListener("resize", fit);

  function refresh(names) {
    const changed = new Set(names);
    for (const view of state.views) if (view.tags.some((t) => changed.has(t))) view.update();
  }
  function refreshAll() { for (const view of state.views) view.update(); }

  setInterval(() => {   // lampeggio comune (stati multistato, colori delle forme)
    state.blinkOn = !state.blinkOn;
    for (const view of state.views) if (view.blinking) view.update();
  }, 500);

  // ---- pop-up ------------------------------------------------------------------------------------
  async function openPopup(msg) {
    if (state.popups[msg.id]) { state.popups[msg.id].node.style.zIndex = String(41 + state.nextId++); return; }
    let page = state.pages[msg.page];
    if (!page) return;
    if (page.locked && !(await unlockSilently(page.id))) {
      const back = el("div", "dialog lock-dialog", document.body);
      const cancel = () => {
        back.remove();
        if (state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify({ type: "command", id: state.nextId++, action: "popup_closed", popup: msg.id }));
      };
      lockPanel(back, page.id, msg.title || page.title, (unlocked) => {
        back.remove();
        state.pages[page.id] = unlocked;
        openPopup(msg);
      }, cancel);
      return;
    }
    page = state.pages[msg.page];
    const node = el("div", "popup", $("popups"));
    const head = el("div", "popup-head", node);
    el("span", "", head).textContent = msg.title || page.title;
    const close = el("button", "x", head);
    close.type = "button";
    close.textContent = "×";
    close.setAttribute("aria-label", "Chiudi");
    const body = el("div", "popup-body", node);
    paintPageBackground(body, page);
    const views = [];
    for (const raw of page.widgets) {
      const spec = substitute(raw, msg.params);
      const view = makeView(spec, { page: page.id, popup: msg.id, params: msg.params }, body);
      if (view) { view.popup = msg.id; views.push(view); state.views.push(view); }
    }
    const viewport = $("viewport").getBoundingClientRect();
    const count = Object.keys(state.popups).length;
    const scale = Math.min(1, (window.innerWidth - 16) / page.width, (window.innerHeight - 60) / (page.height + 32));
    body.style.transformOrigin = "0 0";
    body.style.transform = `scale(${scale})`;
    node.style.width = page.width * scale + "px";
    node.style.height = page.height * scale + 32 + "px";
    node.style.left = Math.max(8, viewport.left + (viewport.width - page.width * scale) / 2 + count * 24) + "px";
    node.style.top = Math.max(48, viewport.top + (viewport.height - page.height * scale - 32) / 2 + count * 24) + "px";
    node.style.zIndex = String(41 + state.nextId++);
    state.popups[msg.id] = { node, views, page: page.id };
    close.addEventListener("click", () => removePopup(msg.id, true));
    node.addEventListener("pointerdown", () => { node.style.zIndex = String(41 + state.nextId++); });
    node.addEventListener("keydown", (e) => { if (e.key === "Escape") removePopup(msg.id, true); });
    dragByHead(head, node);
    for (const view of views) view.update();
  }

  function removePopup(id, notify) {
    const popup = state.popups[id];
    if (!popup) return;
    delete state.popups[id];
    for (const view of popup.views) view.destroy();
    state.views = state.views.filter((v) => v.popup !== id);
    popup.node.remove();
    const page = state.pages[popup.page];
    if (page && page.protected && !Object.values(state.popups).some((p) => p.page === popup.page)) {
      state.pages[popup.page] = lockedCopy(page);   // il server conta i minuti alla chiusura (popup_closed)
    }
    if (notify && state.ws && state.ws.readyState === 1) {
      state.ws.send(JSON.stringify({ type: "command", id: state.nextId++, action: "popup_closed", popup: id }));
    }
  }

  function dragByHead(head, node) {
    let start = null;
    head.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button")) return;
      start = { x: e.clientX, y: e.clientY, left: node.offsetLeft, top: node.offsetTop };
      head.setPointerCapture(e.pointerId);
    });
    head.addEventListener("pointermove", (e) => {
      if (!start) return;
      node.style.left = Math.max(0, Math.min(window.innerWidth - 60, start.left + e.clientX - start.x)) + "px";
      node.style.top = Math.max(0, Math.min(window.innerHeight - 30, start.top + e.clientY - start.y)) + "px";
    });
    head.addEventListener("pointerup", () => { start = null; });
    head.addEventListener("pointercancel", () => { start = null; });
  }

  // ---- allarmi -----------------------------------------------------------------------------------
  function setAlarms(alarms) {
    state.alarms = alarms;
    const active = alarms.filter((a) => a.active).length;
    const unacked = alarms.filter((a) => !a.acked).length;
    const badge = $("alarm-badge");
    badge.textContent = String(active);
    badge.classList.toggle("active", active > 0);
    badge.classList.toggle("unacked", unacked > 0);
    badge.title = `Allarmi attivi: ${active}, da riconoscere: ${unacked}`;
    const rows = $("alarm-rows");
    rows.textContent = "";
    if (!alarms.length) {
      const td = el("td", "", el("tr", "", rows));
      td.colSpan = 4;
      td.textContent = "Nessun allarme";
    }
    for (const alarm of alarms) {
      const tr = el("tr", (alarm.active ? "active" : "") + (alarm.acked ? "" : " unacked"), rows);
      el("td", "", tr).textContent = alarm.raised_at ? new Date(alarm.raised_at).toLocaleString() : "";
      el("td", "", tr).textContent = alarm.text;
      el("td", "", tr).textContent = alarm.condition;
      el("td", "", tr).textContent = (alarm.active ? "attivo" : "rientrato") + (alarm.acked ? "" : ", da riconoscere");
    }
  }
  $("alarm-badge").addEventListener("click", () => $("alarms").classList.toggle("hidden"));
  $("alarms-close").addEventListener("click", () => $("alarms").classList.add("hidden"));

  // ---- oggetti -----------------------------------------------------------------------------------
  // ---- telecamera: il server manda l'ultima immagine e dice fra quanto chiederne un'altra ----------
  function cameraView(view) {
    const s = view.spec, name = String(prop(s, "camera", "") || "").trim();
    const box = el("div", "cam-box", view.node);
    const img = el("img", "", box);
    img.alt = "";
    img.draggable = false;
    img.style.objectFit = { contain: "contain", cover: "cover", stretch: "fill" }[prop(s, "fit", "contain")] || "contain";
    if (s.label) el("div", "cam-title", box).textContent = s.label;
    const stamp = el("div", "cam-time", box);
    const status = el("div", "cam-status", box);
    const showTime = prop(s, "show_time", true);
    const zoomed = [];          // immagini delle finestre ingrandite aperte
    let url = "", timer = 0, stopped = false;
    const setStatus = (text) => { status.textContent = text; status.hidden = !text; };
    setStatus(name ? "In attesa dell'immagine…" : "Nessuna telecamera scelta");
    async function tick() {
      if (stopped || !name) return;
      if (document.hidden) { timer = setTimeout(tick, 1000); return; }
      let next = 3000;
      try {
        const resp = await fetch("/api/camera?name=" + encodeURIComponent(name), { credentials: "same-origin", cache: "no-store" });
        next = Math.min(60, Math.max(0.5, parseFloat(resp.headers.get("X-Camera-Interval")) || 3)) * 1000;
        if (resp.status === 401) { stopped = true; return; }
        if (!resp.ok) {
          let text = resp.status === 404 ? "Telecamera non configurata" : "Segnale assente";
          try { const body = await resp.json(); if (body.error && resp.status !== 404) text += "\n" + body.error; } catch (e) { /* testo semplice */ }
          setStatus(text);
          box.classList.add("lost");
        } else {
          const blob = await resp.blob();
          if (stopped) return;
          const old = url;
          url = URL.createObjectURL(blob);
          img.src = url;
          for (const z of zoomed) z.src = url;
          if (old) setTimeout(() => URL.revokeObjectURL(old), 1000);
          const lost = resp.headers.get("X-Camera-Stale") === "1";
          box.classList.toggle("lost", lost);
          const error = decodeURIComponent(resp.headers.get("X-Camera-Error") || "");
          setStatus(lost ? "Segnale assente" + (error ? "\n" + error : "") : "");
          const t = parseFloat(resp.headers.get("X-Camera-Stamp"));
          stamp.textContent = showTime && t ? new Date(t * 1000).toLocaleString() : "";
          stamp.hidden = !stamp.textContent;
        }
      } catch (e) {
        setStatus("Segnale assente");
        box.classList.add("lost");
      }
      if (!stopped) timer = setTimeout(tick, next);
    }
    stamp.hidden = true;
    tick();
    if (prop(s, "zoom", true) && name) {
      view.node.classList.add("touch");
      view.node.addEventListener("click", () => {
        if (!url) return;
        const back = el("div", "dialog cam-zoom", document.body);
        const big = el("img", "", back);
        big.alt = "";
        big.src = url;
        zoomed.push(big);
        back.title = "Tocca per chiudere";
        back.addEventListener("click", () => { back.remove(); zoomed.splice(zoomed.indexOf(big), 1); });
      });
    }
    const destroy = view.destroy;
    view.destroy = () => {
      stopped = true;
      clearTimeout(timer);
      if (url) URL.revokeObjectURL(url);
      for (const z of zoomed) z.parentNode && z.parentNode.remove();
      destroy();
    };
  }

  function makeView(spec, ctx, parent) {
    const factory = WIDGETS[spec.type];
    if (!factory) return null;
    const node = el("div", "w w-" + spec.type, parent);
    node.style.left = spec.x + "px";
    node.style.top = spec.y + "px";
    node.style.width = spec.width + "px";
    node.style.height = spec.height + "px";
    const view = {
      spec, ctx, node, popup: ctx.popup, blinking: false,
      tags: [spec.tag, spec.hide_tag, spec.disable_tag].filter(Boolean),
      draw: () => {}, destroy: () => node.remove(),
    };
    factory(view);
    const draw = view.draw;
    view.update = () => {
      const hidden = spec.hide_tag && condition(spec.hide_tag, spec.hide_when !== false) === true;
      node.classList.toggle("hidden", Boolean(hidden));
      const disabled = spec.disable_tag && condition(spec.disable_tag, spec.disable_when !== false) !== false;
      node.classList.toggle("disabled", Boolean(disabled));
      if (!hidden) draw();
    };
    return view;
  }

  function command(view, action, extra) {
    return send({ action, page: view.ctx.page, popup: view.ctx.popup, widget: view.spec.id, ...(extra || {}) });
  }

  // ---- ricette ---------------------------------------------------------------------------------
  function tagFmt(name, value) {
    const meta = state.tags[name] || {};
    if (value === null || value === undefined) return "—";
    if (typeof value === "boolean") return value ? "1" : "0";
    const text = typeof value === "number" ? value.toLocaleString(undefined, { maximumFractionDigits: meta.integer ? 0 : 4 }) : String(value);
    return meta.unit ? `${text} ${meta.unit}` : text;
  }
  function sameValue(a, b) {
    if (a === null || a === undefined || b === null || b === undefined) return false;
    const x = num(a), y = num(b);
    return x !== null && y !== null ? Math.abs(x - y) < 1e-9 : String(a) === String(b);
  }
  function recipeDialog(title) {   // finestra modale; le conferme (#dialog) le stanno sopra
    const back = el("div", "dialog recipe-dialog", document.body);
    const box = el("div", "dialog-box recipe-box", back);
    el("h3", "", box).textContent = title;
    const body = el("div", "recipe-body", box);
    const buttons = el("div", "dialog-buttons", box);
    const cancel = el("button", "secondary", buttons);
    cancel.type = "button";
    cancel.textContent = "Annulla";
    const ok = el("button", "", buttons);
    ok.type = "button";
    const close = () => { back.remove(); document.removeEventListener("keydown", onKey); };
    const onKey = (e) => { if (e.key === "Escape" && $("dialog").classList.contains("hidden")) close(); };
    document.addEventListener("keydown", onKey);
    cancel.addEventListener("click", close);
    return { body, ok, close };
  }
  function valuesTable(parent, recipe, saved) {
    const table = el("table", "recipe-table", parent);
    const head = el("tr", "", el("thead", "", table));
    for (const text of saved ? ["Tag", "Salvato", "Attuale"] : ["Tag", "Valore attuale"]) el("th", "", head).textContent = text;
    const tbody = el("tbody", "", table);
    for (const name of recipe.tags) {
      const row = el("tr", "", tbody);
      const meta = state.tags[name] || {};
      const cell = el("td", "", row);
      cell.textContent = name;
      cell.title = meta.description || "";
      if (!meta.writable) { row.classList.add("readonly"); cell.title = (cell.title ? cell.title + " — " : "") + "sola lettura: non viene reimpostato"; }
      const v = tagValue(name), current = v && v[1] ? v[0] : null;
      if (saved) {
        const has = Object.prototype.hasOwnProperty.call(saved, name);
        el("td", "", row).textContent = has ? tagFmt(name, saved[name]) : "non salvato";
        if (has && meta.writable && !sameValue(saved[name], current)) row.classList.add("diff");
      }
      el("td", "", row).textContent = current === null ? "nessun valore" : tagFmt(name, current);
    }
    return table;
  }

  async function saveRecipe(view, recipe) {
    const list = await command(view, "recipe_list");
    if (!list) return;
    const names = list.saved.map((d) => d.name);
    const dlg = recipeDialog(`Salva ricetta «${recipe.name}»`);
    const label = el("label", "recipe-name", dlg.body);
    label.textContent = "Nome";
    const input = el("input", "", label);
    input.maxLength = 100;
    input.autocomplete = "off";
    input.setAttribute("list", "recipe-names");
    const datalist = el("datalist", "", label);
    datalist.id = "recipe-names";
    for (const n of names) el("option", "", datalist).value = n;
    valuesTable(dlg.body, recipe, null);
    dlg.ok.textContent = "Salva";
    const submit = async () => {
      const name = input.value.trim();
      if (!name) { toast("Scrivi un nome", true); input.focus(); return; }
      const exists = names.some((n) => n.toLowerCase() === name.toLowerCase());
      if (exists && !(await confirmDialog(`«${name}» esiste già: sovrascrivere?`))) return;
      const result = await command(view, "recipe_save", { name, overwrite: exists });
      if (result) { dlg.close(); toast(result.text || "Ricetta salvata"); }
    };
    dlg.ok.addEventListener("click", submit);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
    input.focus();
  }

  async function loadRecipe(view, recipe) {
    const list = await command(view, "recipe_list");
    if (!list) return;
    if (!list.saved.length) { toast(`Nessun salvataggio della ricetta «${recipe.name}»`, true); return; }
    const dlg = recipeDialog(`Carica ricetta «${recipe.name}»`);
    const select = el("select", "recipe-select", dlg.body);
    select.size = Math.min(6, Math.max(2, list.saved.length));
    for (const d of list.saved) {
      const option = el("option", "", select);
      option.value = d.name;
      option.textContent = d.saved ? `${d.name}  —  ${d.saved}` : d.name;
    }
    const detail = el("div", "recipe-detail", dlg.body);
    const note = el("p", "recipe-note", dlg.body);
    note.textContent = "In arancione i valori diversi da quelli attuali.";
    dlg.ok.textContent = "Carica nei tag";
    dlg.ok.disabled = true;
    let chosen = null, seq = 0;
    const show = async () => {
      const name = select.value, mine = ++seq;
      chosen = null;
      dlg.ok.disabled = true;
      const data = await command(view, "recipe_read", { name });
      if (mine !== seq || !document.body.contains(detail)) return;
      detail.textContent = "";
      if (!data) return;
      chosen = data;
      valuesTable(detail, recipe, data.values);
      dlg.ok.disabled = false;
    };
    select.addEventListener("change", show);
    dlg.ok.addEventListener("click", async () => {
      if (!chosen) return;
      if (!(await confirmDialog(`Caricare «${chosen.name}» e scrivere i valori nei tag della ricetta?`))) return;
      const result = await command(view, "recipe_load", { name: chosen.name });
      if (result) { dlg.close(); toast(result.text || "Ricetta caricata"); }
    });
    select.selectedIndex = 0;
    select.focus();
    show();
  }

  // ---- log e storico ------------------------------------------------------------------------------
  const LOG_LEVEL_RE = /\|\s*(TRACE|DEBUG|INFO|SUCCESS|WARNING|ERROR|CRITICAL)\s*\|/;
  const HISTORY_RANGES = [["Ultima ora", 1], ["Ultime 8 ore", 8], ["Ultime 24 ore", 24], ["Ultimi 7 giorni", 168],
    ["Ultimi 30 giorni", 720], ["Intervallo personalizzato", 0]];
  function sizeText(n) {
    for (const unit of ["B", "kB", "MB", "GB"]) {
      if (n < 1024 || unit === "GB") return unit === "B" ? `${n} B` : `${n.toFixed(1)} ${unit}`;
      n /= 1024;
    }
    return "";
  }
  function stamp(epoch, ms) {
    const d = new Date(epoch * 1000), p = (n, w) => String(n).padStart(w || 2, "0");
    return `${p(d.getDate())}/${p(d.getMonth() + 1)}/${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
      + (ms ? "." + p(d.getMilliseconds(), 3) : "");
  }
  function localInput(date) {   // valore per <input type="datetime-local">
    const p = (n) => String(n).padStart(2, "0");
    return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}T${p(date.getHours())}:${p(date.getMinutes())}`;
  }
  function recordValue(r) {
    if (r[3] !== null && r[3] !== undefined) return String(r[3]);
    if (r[2] === null || r[2] === undefined) return "";
    return String(r[2]).replace(".", ",");
  }
  function labeled(parent, text, node) {
    const label = el("label", "viewer-field", parent);
    el("span", "", label).textContent = text;
    label.appendChild(node);
    return node;
  }
  function option(select, value, text) {
    const o = el("option", "", select);
    o.value = value;
    o.textContent = text;
    return o;
  }

  function openViewer(tab, tag) {
    const old = document.querySelector(".viewer");
    if (old) old.remove();
    const root = el("div", "viewer", document.body);
    const head = el("div", "viewer-head", root);
    el("strong", "", head).textContent = "Log e storico";
    const tabs = el("div", "viewer-tabs", head);
    el("span", "bar-spacer", head);
    const close = el("button", "x", head);
    close.type = "button";
    close.textContent = "×";
    close.setAttribute("aria-label", "Chiudi");
    const bodies = {}, buttons = {};
    const cleanups = [];
    const select = (name) => {
      for (const key of Object.keys(bodies)) {
        bodies[key].classList.toggle("hidden", key !== name);
        buttons[key].classList.toggle("active", key === name);
      }
      if (name === "log" && bodies.log.start) bodies.log.start();
    };
    for (const [key, text] of [["log", "Log"], ["storico", "Storico"]]) {
      const b = el("button", "viewer-tab", tabs);
      b.type = "button";
      b.textContent = text;
      b.addEventListener("click", () => select(key));
      buttons[key] = b;
      bodies[key] = el("div", "viewer-body hidden", root);
    }
    const shut = () => { for (const fn of cleanups) fn(); root.remove(); document.removeEventListener("keydown", onKey); };
    const onKey = (e) => { if (e.key === "Escape") shut(); };
    document.addEventListener("keydown", onKey);
    close.addEventListener("click", shut);
    buildLogTab(bodies.log, cleanups);
    buildHistoryTab(bodies.storico, tag);
    select(tab);
  }

  function buildLogTab(body, cleanups) {
    if (!canWrite()) {
      el("p", "viewer-status", body).textContent = "I file di log sono riservati agli operatori.";
      return;
    }
    const bar = el("div", "viewer-bar", body);
    const file = labeled(bar, "File", el("select", ""));
    const level = labeled(bar, "Livello minimo", el("select", ""));
    for (const [v, t] of [["", "Tutti"], ["DEBUG", "DEBUG"], ["INFO", "INFO"], ["WARNING", "WARNING"], ["ERROR", "ERROR"]]) option(level, v, t);
    const text = labeled(bar, "Contiene", el("input", ""));
    text.placeholder = "testo da cercare";
    const reload = el("button", "", bar);
    reload.type = "button";
    reload.textContent = "Aggiorna";
    const autoLabel = el("label", "viewer-check", bar);
    const auto = el("input", "", autoLabel);
    auto.type = "checkbox";
    el("span", "", autoLabel).textContent = "Aggiornamento automatico";
    const out = el("pre", "viewer-log", body);
    const status = el("p", "viewer-status", body);
    let timer = null, started = false, seq = 0;

    async function loadFiles() {
      const { status: code, data } = await api("/api/logs");
      if (code !== 200) { status.textContent = data.error || "Elenco dei log non disponibile"; return; }
      const current = file.value;
      file.textContent = "";
      for (const f of data.files) option(file, f.name, `${f.name}  (${sizeText(f.size)})`);
      if (!data.files.length) status.textContent = data.error || "Nessun file di log nella cartella.";
      if (current && data.files.some((f) => f.name === current)) file.value = current;
    }
    async function loadLog(poll) {
      if (!file.value) return;
      const mine = ++seq;
      const q = new URLSearchParams({ f: file.value, level: level.value, text: text.value.trim() });
      if (poll) q.set("poll", "1");
      const { status: code, data } = await api("/api/log?" + q.toString());
      if (mine !== seq || !document.body.contains(out)) return;
      if (code !== 200) { status.textContent = data.error || "File non leggibile"; return; }
      const atBottom = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
      out.textContent = "";
      let cls = "";
      const frag = document.createDocumentFragment();
      for (const line of data.lines) {
        const m = LOG_LEVEL_RE.exec(line);
        if (m) cls = m[1] === "ERROR" || m[1] === "CRITICAL" ? "error" : m[1] === "WARNING" ? "warning" : m[1] === "DEBUG" || m[1] === "TRACE" ? "debug" : "";
        const row = el("div", cls, frag);
        row.textContent = line || " ";
      }
      out.appendChild(frag);
      if (!poll || atBottom) out.scrollTop = out.scrollHeight;
      status.textContent = `${data.lines.length} righe` + (data.truncated ? " (solo l'ultima parte del file)" : "") + ` · ${sizeText(data.size)}`;
    }
    let debounce = null;
    text.addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(() => loadLog(false), 400); });
    level.addEventListener("change", () => loadLog(false));
    file.addEventListener("change", () => loadLog(false));
    reload.addEventListener("click", async () => { await loadFiles(); loadLog(false); });
    auto.addEventListener("change", () => {
      clearInterval(timer);
      timer = auto.checked ? setInterval(() => loadLog(true), 5000) : null;
    });
    cleanups.push(() => { clearInterval(timer); clearTimeout(debounce); });
    body.start = async () => {
      if (started) return;
      started = true;
      await loadFiles();
      loadLog(false);
    };
  }

  function buildHistoryTab(body, tag) {
    const bar = el("div", "viewer-bar", body);
    const tagSelect = labeled(bar, "Tag", el("select", ""));
    option(tagSelect, "", "Tutti i tag");
    for (const [name, description] of state.project.tag_list || []) option(tagSelect, name, description ? `${name} — ${description}` : name);
    if (tag) tagSelect.value = tag;
    const range = labeled(bar, "Periodo", el("select", ""));
    for (const [text, hours] of HISTORY_RANGES) option(range, String(hours), text);
    range.value = "24";
    const start = labeled(bar, "Dal", el("input", ""));
    const end = labeled(bar, "al", el("input", ""));
    start.type = end.type = "datetime-local";
    const now = new Date();
    start.value = localInput(new Date(now.getTime() - 86400000));
    end.value = localInput(now);
    const limit = labeled(bar, "Massimo", el("select", ""));
    for (const n of [500, 2000, 5000, 20000]) option(limit, String(n), `${n} record`);
    limit.value = "2000";
    const search = el("button", "", bar);
    search.type = "button";
    search.textContent = "Cerca";
    const exportButton = el("button", "secondary", bar);
    exportButton.type = "button";
    exportButton.textContent = "Esporta CSV";
    exportButton.disabled = true;
    const wrap = el("div", "viewer-table", body);
    const table = el("table", "", wrap);
    const headRow = el("tr", "", el("thead", "", table));
    for (const t of ["Data e ora", "Tag", "Valore", "Unità", "Qualità"]) el("th", "", headRow).textContent = t;
    const tbody = el("tbody", "", table);
    const status = el("p", "viewer-status", body);
    const units = {};
    for (const [name, , unit] of state.project.tag_list || []) units[name] = unit;
    let records = [];
    const custom = () => {
      const on = range.value === "0";
      start.parentNode.classList.toggle("hidden", !on);
      end.parentNode.classList.toggle("hidden", !on);
    };
    range.addEventListener("change", custom);
    custom();

    async function run() {
      const q = new URLSearchParams({ tag: tagSelect.value, limit: limit.value });
      if (range.value === "0") {
        const a = new Date(start.value).getTime() / 1000, b = new Date(end.value).getTime() / 1000;
        if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a) { status.textContent = "Intervallo non valido: la fine deve essere dopo l'inizio."; return; }
        q.set("start", String(a));
        q.set("end", String(b));
      } else {
        q.set("hours", range.value);
      }
      search.disabled = true;
      status.textContent = "Ricerca nello storico…";
      try {
        const { status: code, data } = await api("/api/records?" + q.toString());
        if (code !== 200 || data.error) { status.textContent = "Errore: " + (data.error || `risposta ${code}`); return; }
        records = data.records;
        tbody.textContent = "";
        const frag = document.createDocumentFragment();
        for (const r of records) {
          const row = el("tr", "", frag);
          el("td", "", row).textContent = stamp(r[0]);
          el("td", "", row).textContent = r[1];
          el("td", "num", row).textContent = recordValue(r);
          el("td", "", row).textContent = units[r[1]] || "";
          const q2 = el("td", r[4] !== "GOOD" ? "bad" : "", row);
          q2.textContent = r[4];
        }
        tbody.appendChild(frag);
        exportButton.disabled = !records.length;
        status.textContent = `${records.length} record, dal più recente` + (records.length >= data.limit ? " (raggiunto il massimo: restringi il periodo o aumenta il limite)" : "");
      } finally {
        search.disabled = false;
      }
    }
    search.addEventListener("click", run);
    exportButton.addEventListener("click", () => {     // CSV per Excel in italiano: ; e virgola decimale
      const lines = ["data_ora;tag;valore;unita;qualita"];
      const cell = (v) => /[;"\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v;
      for (const r of records) lines.push([stamp(r[0], true), r[1], recordValue(r), units[r[1]] || "", r[4]].map((v) => cell(String(v))).join(";"));
      const blob = new Blob(["\ufeff" + lines.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" });
      const a = el("a", "", document.body);
      const d = new Date(), p = (n) => String(n).padStart(2, "0");
      a.href = URL.createObjectURL(blob);
      a.download = `storico_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}.csv`;
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    });
    if (tag) run();
  }

  // ---- bersagli AIS: radar ed elenco dal tag AIS.targets (JSON) ---------------------------------
  const AIS_RANGES = [0.25, 0.5, 1, 1.5, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48];
  function aisNum(v, d, unit) {
    if (v === null || v === undefined) return "—";
    return v.toFixed(d).replace(".", ",") + (unit ? " " + unit : "");
  }
  function aisLatLon(v, pos, neg) {
    if (v === null || v === undefined) return "—";
    const deg = Math.floor(Math.abs(v)), min = (Math.abs(v) - deg) * 60;
    return `${deg}°${min.toFixed(3).padStart(6, "0")}'${v >= 0 ? pos : neg}`.replace(".", ",");
  }
  function aisDetails(t) {
    const kind = [`classe ${t.cls || "?"}`, t.type_text, t.status_text].filter(Boolean).join(" · ");
    const lines = [
      `${t.name || t.mmsi}  (MMSI ${t.mmsi}${t.callsign ? ", " + t.callsign : ""})`, kind,
      `${aisLatLon(t.lat, "N", "S")}  ${aisLatLon(t.lon, "E", "W")}`,
      `SOG ${aisNum(t.sog, 1, "kn")}   COG ${aisNum(t.cog, 0, "°")}   prua ${aisNum(t.hdg, 0, "°")}`,
      `distanza ${aisNum(t.dist, 2, "nm")}   rilevamento ${aisNum(t.brg, 0, "°")}`,
      `CPA ${aisNum(t.cpa, 2, "nm")}   TCPA ${aisNum(t.tcpa, 1, "min")}`,
    ];
    const size = [t.len, t.beam].filter(Boolean).map((x) => aisNum(x, 0)).join(" × ");
    const extra = [size ? size + " m" : "", t.dest ? "→ " + t.dest : ""].filter(Boolean).join("  ");
    if (extra) lines.push(extra);
    return lines;
  }
  function aisTargets(view) {
    const s = view.spec, getCtx = canvasFor(view);
    const canvas = view.node.querySelector("canvas");
    const mode = String(prop(s, "view", "radar+elenco"));
    const cpaAlarm = num(prop(s, "cpa_alarm_nm", 0.5)) ?? 0.5, tcpaAlarm = num(prop(s, "tcpa_alarm_min", 15)) ?? 15;
    const vectorMin = Math.max(0, num(prop(s, "vector_min", 6)) ?? 6), names = prop(s, "show_names", true);
    const fs = Math.max(7, prop(s, "font_size", 11)), font = `${fs}px system-ui, sans-serif`;
    const want = num(prop(s, "range_nm", 6)) ?? 6;
    let rangeIndex = AIS_RANGES.reduce((best, r, i) => (Math.abs(r - want) < Math.abs(AIS_RANGES[best] - want) ? i : best), 0);
    let selected = null, hits = [], rows = [], zoom = {};
    const danger = (t) => t.cpa != null && t.tcpa != null && t.tcpa >= 0 && t.tcpa <= tcpaAlarm && t.cpa <= cpaAlarm;
    const sorted = (list) => [...list].sort((a, b) => (danger(b) - danger(a)) || ((a.dist ?? Infinity) - (b.dist ?? Infinity)));
    function data() {
      const v = tagValue(s.tag);
      if (!v || v[0] === null || v[0] === undefined) return { own: null, targets: [], total: 0, error: "in attesa dei dati AIS" };
      try {
        const d = typeof v[0] === "string" ? JSON.parse(v[0]) : v[0];
        const targets = (d.targets || []).filter((t) => t && t.mmsi);
        return { own: d.own || null, targets, total: d.total ?? targets.length, error: "" };
      } catch (e) {
        return { own: null, targets: [], total: 0, error: "dati AIS non validi: collegare un tag String con indirizzo AIS.targets" };
      }
    }
    function areas() {
      const capH = caption(s) ? 18 : 0, bw = s.width, bh = s.height - capH;
      if (mode === "radar") return { capH, radar: { x: 0, y: capH, w: bw, h: bh }, list: null };
      if (mode === "elenco") return { capH, radar: null, list: { x: 0, y: capH, w: bw, h: bh } };
      const side = Math.min(bh, bw * 0.55);
      return { capH, radar: { x: 0, y: capH, w: side, h: side }, list: { x: side + 8, y: capH, w: bw - side - 8, h: bh } };
    }
    function ship(ctx, x, y, course, rot, color, size, filled) {
      const a = (course - rot) * Math.PI / 180, c = Math.cos(a), sn = Math.sin(a);
      const r = (px, py) => [x + px * c - py * sn, y + px * sn + py * c];
      ctx.beginPath();
      for (const [i, p] of [r(0, -size * 1.6), r(size * 0.55, size * 0.9), r(0, size * 0.5), r(-size * 0.55, size * 0.9)].entries()) (i ? ctx.lineTo : ctx.moveTo).call(ctx, ...p);
      ctx.closePath();
      ctx.lineWidth = 1.5; ctx.strokeStyle = color; ctx.stroke();
      ctx.globalAlpha = filled ? 1 : 0.25; ctx.fillStyle = color; ctx.fill(); ctx.globalAlpha = 1;
    }
    function details(ctx, box, t, fromBottom) {
      const lines = aisDetails(t), line = fs + 4, h = line * lines.length + 10;
      const y0 = fromBottom ? box.y + box.h - h : box.y;
      roundRect(ctx, box.x, y0, box.w, h, 4);
      ctx.fillStyle = "rgba(20,26,31,0.92)"; ctx.fill(); ctx.strokeStyle = "#f5b041"; ctx.lineWidth = 1; ctx.stroke();
      ctx.textAlign = "left";
      lines.forEach((text, i) => {
        ctx.font = (i === 0 ? "bold " : "") + font;
        ctx.fillStyle = i === 5 && danger(t) ? "#e74c3c" : i === 1 ? MUTED : TEXT;
        ctx.fillText(text, box.x + 8, y0 + 5 + line * i + line / 2, box.w - 16);
      });
      ctx.font = font;
    }
    function radar(ctx, area, d) {
      const side = Math.min(area.w, area.h), sx = area.x + (area.w - side) / 2, sy = area.y + (area.h - side) / 2;
      roundRect(ctx, sx, sy, side, side, 4); ctx.fillStyle = "#0d1418"; ctx.fill(); ctx.strokeStyle = "#39424c"; ctx.lineWidth = 1; ctx.stroke();
      const cx = sx + side / 2, cy = sy + side / 2, radius = side / 2 - 14, range = AIS_RANGES[rangeIndex], scale = radius / range;
      const stale = isStale(s.tag) || Boolean(d.error);
      const rot = prop(s, "orientation", "nord") === "prua" && d.own ? (d.own.hdg ?? d.own.cog ?? 0) : 0;
      for (const i of [1, 2, 3]) {
        const r = radius * i / 3;
        ctx.setLineDash(i < 3 ? [4, 4] : []); ctx.strokeStyle = "#2a3640";
        ctx.beginPath(); ctx.arc(cx, cy, r, 0, 2 * Math.PI); ctx.stroke();
        ctx.setLineDash([]); ctx.fillStyle = "#56606b"; ctx.textAlign = "left";
        ctx.fillText(String(range * i / 3).replace(".", ","), cx + r * 0.71 + 3, cy + r * 0.71 + 8);
      }
      const n = -rot * Math.PI / 180;
      ctx.fillStyle = MUTED; ctx.textAlign = "center";
      ctx.fillText("N", cx + (radius + 7) * Math.sin(n), cy - (radius + 7) * Math.cos(n));
      if (d.own) {
        const course = d.own.hdg ?? d.own.cog;
        if (course != null) {
          const a = (course - rot) * Math.PI / 180;
          ctx.strokeStyle = MUTED; ctx.lineWidth = 1;
          ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(cx + radius * Math.sin(a), cy - radius * Math.cos(a)); ctx.stroke();
        }
        ship(ctx, cx, cy, course ?? 0, rot, "#ffffff", 9, true);
      }
      for (const t of sorted(d.targets).reverse()) {
        if (t.dist == null || t.brg == null || t.dist > range) continue;
        const a = (t.brg - rot) * Math.PI / 180, x = cx + t.dist * scale * Math.sin(a), y = cy - t.dist * scale * Math.cos(a);
        hits.push([x, y, t.mmsi]);
        const fixed = t.cls === "AtoN" || t.cls === "base";
        const color = stale ? STALE : danger(t) ? "#e74c3c" : fixed ? "#f1c40f" : t.cls === "B" ? "#3fa7ff" : "#2ecc71";
        const course = t.hdg ?? t.cog;
        if (vectorMin && t.sog && t.cog != null) {
          const len = t.sog * vectorMin / 60 * scale, c = (t.cog - rot) * Math.PI / 180;
          ctx.strokeStyle = color; ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + len * Math.sin(c), y - len * Math.cos(c)); ctx.stroke();
        }
        ctx.strokeStyle = color; ctx.lineWidth = 1.5;
        if (fixed) {
          ctx.beginPath(); ctx.moveTo(x, y - 6); ctx.lineTo(x + 6, y); ctx.lineTo(x, y + 6); ctx.lineTo(x - 6, y); ctx.closePath(); ctx.stroke();
        } else if (course == null || ((t.sog || 0) < 0.5 && t.hdg == null)) {
          ctx.beginPath(); ctx.arc(x, y, 5, 0, 2 * Math.PI); ctx.stroke();
        } else {
          ship(ctx, x, y, course, rot, color, t.cls === "B" ? 7 : 8, false);
        }
        if (t.mmsi === selected) { ctx.strokeStyle = "#f5b041"; ctx.lineWidth = 2; ctx.strokeRect(x - 11, y - 11, 22, 22); }
        if (names && t.name) { ctx.fillStyle = stale ? STALE : TEXT; ctx.textAlign = "left"; ctx.fillText(t.name, x + 9, y + 1); }
      }
      ctx.fillStyle = MUTED; ctx.textAlign = "left";
      ctx.fillText(String(range).replace(".", ",") + " nm", sx + 6, sy + side - 12);
      const size = Math.max(24, Math.min(34, side / 9));
      ["+", "−"].forEach((label, i) => {
        const r = { x: sx + side - (size + 4) * (2 - i), y: sy + 4, w: size, h: size };
        zoom[label] = r;
        roundRect(ctx, r.x, r.y, r.w, r.h, 3); ctx.fillStyle = "#2b333b"; ctx.fill(); ctx.strokeStyle = "#56606b"; ctx.lineWidth = 1; ctx.stroke();
        ctx.fillStyle = TEXT; ctx.textAlign = "center"; ctx.fillText(label, r.x + r.w / 2, r.y + r.h / 2);
      });
      const message = d.error || (d.own ? "" : "posizione propria non disponibile");
      if (message) { ctx.fillStyle = MUTED; ctx.textAlign = "center"; ctx.fillText(message, cx, sy + side - 40, side - 20); }
      const sel = d.targets.find((t) => t.mmsi === selected);
      if (sel && mode === "radar") details(ctx, { x: sx + 6, y: sy, w: side - 12, h: side - 26 }, sel, true);
    }
    function list(ctx, area, d) {
      const line = fs + 10, sel = d.targets.find((t) => t.mmsi === selected);
      const detailsH = sel ? (fs + 4) * 7 + 12 : 0;
      const table = { x: area.x, y: area.y, w: area.w, h: area.h - detailsH };
      const cols = [["Nome", 0.31, "left"], ["Dist", 0.13, "right"], ["Rlv", 0.14, "right"], ["SOG", 0.12, "right"], ["CPA", 0.14, "right"], ["TCPA", 0.16, "right"]];
      const cells = (row, y, color) => {
        let x = table.x;
        cols.forEach(([, share, align], i) => {
          const w = table.w * share;
          ctx.fillStyle = color; ctx.textAlign = align;
          ctx.fillText(row[i], align === "left" ? x + 3 : x + w - 3, y + line / 2, w - 6);
          x += w;
        });
      };
      cells(cols.map((c) => c[0]), table.y, MUTED);
      ctx.strokeStyle = "#39424c"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(table.x, table.y + line); ctx.lineTo(table.x + table.w, table.y + line); ctx.stroke();
      const stale = isStale(s.tag) || Boolean(d.error), all = sorted(d.targets);
      let y = table.y + line + 2, shown = 0;
      for (const t of all) {
        if (y + line > table.y + table.h) break;
        rows.push([table.x, y, table.w, line, t.mmsi]);
        if (t.mmsi === selected) { ctx.fillStyle = "rgba(245,176,65,0.24)"; ctx.fillRect(table.x, y, table.w, line); }
        else if (shown % 2) { ctx.fillStyle = "rgba(255,255,255,0.04)"; ctx.fillRect(table.x, y, table.w, line); }
        cells([String(t.name || t.mmsi), aisNum(t.dist, 2), aisNum(t.brg, 0, "°"), aisNum(t.sog, 1), aisNum(t.cpa, 2),
               t.tcpa == null || t.tcpa >= 0 ? aisNum(t.tcpa, 1) : "—"], y, stale ? STALE : danger(t) ? "#e74c3c" : TEXT);
        y += line; shown++;
      }
      ctx.fillStyle = MUTED;
      if (!all.length) { ctx.textAlign = "center"; ctx.fillText(d.error || "nessun bersaglio", table.x + table.w / 2, y + line / 2, table.w - 10); }
      else if (shown < all.length) { ctx.textAlign = "right"; ctx.fillText(`… altri ${all.length - shown}`, table.x + table.w - 4, y + line / 2); }
      if (sel) details(ctx, { x: area.x, y: area.y + area.h - detailsH, w: area.w, h: detailsH }, sel, false);
    }
    canvas.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const rect = canvas.getBoundingClientRect();
      const px = (e.clientX - rect.left) * s.width / rect.width, py = (e.clientY - rect.top) * s.height / rect.height;
      for (const [label, r] of Object.entries(zoom)) {
        if (px >= r.x && px <= r.x + r.w && py >= r.y && py <= r.y + r.h) {
          rangeIndex = Math.min(AIS_RANGES.length - 1, Math.max(0, rangeIndex + (label === "+" ? -1 : 1)));
          view.update(); return;
        }
      }
      let pick = null, best = 16;
      for (const [x, y, mmsi] of hits) { const dd = Math.hypot(x - px, y - py); if (dd <= best) { best = dd; pick = mmsi; } }
      if (pick === null) for (const [x, y, w, h, mmsi] of rows) if (px >= x && px <= x + w && py >= y && py <= y + h) pick = mmsi;
      selected = pick === null || pick === selected ? null : pick;
      view.update();
    });
    view.draw = () => {
      const ctx = getCtx(), d = data(), a = areas();
      if (selected !== null && !d.targets.some((t) => t.mmsi === selected)) selected = null;
      hits = []; rows = []; zoom = {};
      ctx.font = font; ctx.textBaseline = "middle";
      if (a.capH) {
        ctx.fillStyle = MUTED; ctx.textAlign = "left"; ctx.fillText(caption(s), 0, a.capH / 2);
        if (!d.error) { ctx.textAlign = "right"; ctx.fillText(`${d.total} bersagli`, s.width, a.capH / 2); }
      }
      if (a.radar) radar(ctx, a.radar, d);
      if (a.list) list(ctx, a.list, d);
      ctx.textAlign = "start";
    };
  }

  // ---- slider e manopola: trascinamento relativo, scrittura al rilascio (o continua) ------------
  function potLimits(s) {
    let lo = num(prop(s, "min", 0)), hi = num(prop(s, "max", 100)), step = Math.abs(num(prop(s, "step", 1)) ?? 0);
    if (lo === null || hi === null || hi <= lo) { lo = 0; hi = 100; }
    if (!(step > 0) || step > hi - lo) step = 0;
    return { lo, hi, step };
  }
  function potSnap(s, v) {
    const { lo, hi, step } = potLimits(s);
    v = Math.max(lo, Math.min(hi, v));
    if (step) v = Math.max(lo, Math.min(hi, Math.round((lo + Math.round((v - lo) / step) * step) * 1e9) / 1e9));
    return v;
  }
  function potentiometer(view, kind) {
    const s = view.spec, getCtx = canvasFor(view);
    const canvas = view.node.querySelector("canvas");
    canvas.style.touchAction = "none";
    const meta = state.tags[s.tag] || {};
    const decimals = meta.integer ? 0 : prop(s, "decimals", 0);
    const vertical = String(prop(s, "orientation", "horizontal")).toLowerCase().startsWith("v");
    const sweep = Math.min(340, Math.max(90, num(prop(s, "sweep", 270)) ?? 270));
    const fs = Math.max(6, prop(s, "font_size", 14));
    const showValue = prop(s, "show_value", true);
    const cap = caption(s);
    let preview = null, drag = null, lastSent = 0, pendingSince = 0;
    const current = () => { const v = good(s.tag); return typeof v === "number" ? v : null; };
    const shown = () => (preview !== null ? preview : current());
    const text = (v) => (v === null ? "—" : `${fmt(v, decimals)} ${unitOf(s)}`.trim());
    const H = 22;
    const sliderRects = () => {
      if (vertical) {   // stretto: didascalia e valore su due righe, massimo sopra la corsa
        const capH = cap ? 16 : 0, head = capH + (showValue ? fs + 6 : 0);
        return { head, capH, track: { x: 0, y: head + 12 + H / 2, w: s.width, h: Math.max(10, s.height - head - 12 - H - 14) } };
      }
      const head = cap || showValue ? fs + 8 : 0;
      return { head, track: { x: H / 2, y: head, w: Math.max(10, s.width - H), h: Math.max(10, s.height - head - 14) } };
    };
    const knobGeo = () => {
      const capH = cap ? 16 : 0, valH = showValue ? fs + 6 : 0;
      const size = Math.max(20, Math.min(s.width, s.height - capH - valH) - 8);
      return { cx: s.width / 2, cy: capH + 4 + size / 2, r: size / 2, capH, valY: capH + size + 6, valH };
    };
    const angleFor = (f) => (90 + sweep / 2 - sweep * f) * Math.PI / 180;   // 0 = destra, antiorario
    const writable = () => canWrite() && meta.writable && !view.node.classList.contains("disabled");

    async function commit(v, ask) {
      v = potSnap(s, v);
      if (ask && prop(s, "confirm", false) && !(await confirmDialog(`Impostare ${cap || s.tag} a ${text(v)}?`))) {
        preview = null; view.update(); return;
      }
      preview = v; pendingSince = Date.now(); view.update();
      if (!(await command(view, "set", { value: v }))) { preview = null; view.update(); }
    }
    const local = (e) => {
      const rect = canvas.getBoundingClientRect();
      return { x: (e.clientX - rect.left) * s.width / rect.width, y: (e.clientY - rect.top) * s.height / rect.height };
    };
    canvas.addEventListener("pointerdown", (e) => {
      if (!writable() || e.button !== 0) return;
      canvas.setPointerCapture(e.pointerId);
      const { lo } = potLimits(s);
      const p = local(e), base = current() ?? lo;
      drag = { start: p, base, turned: 0 };
      if (kind === "knob") { const g = knobGeo(); drag.angle = Math.atan2(g.cy - p.y, p.x - g.cx) * 180 / Math.PI; }
      preview = potSnap(s, base);
      view.update();
    });
    canvas.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const { lo, hi } = potLimits(s), p = local(e);
      let delta;
      if (kind === "slider") {
        const t = sliderRects().track;
        delta = vertical ? (drag.start.y - p.y) / t.h * (hi - lo) : (p.x - drag.start.x) / t.w * (hi - lo);
      } else {
        const g = knobGeo();
        if (Math.hypot(p.x - g.cx, p.y - g.cy) < g.r * 0.25) delta = drag.turned / sweep * (hi - lo) + (drag.start.y - p.y) / (2 * g.r) * (hi - lo);
        else {
          const a = Math.atan2(g.cy - p.y, p.x - g.cx) * 180 / Math.PI;
          let d = drag.angle - a;
          d = ((d + 180) % 360 + 360) % 360 - 180;
          drag.angle = a;
          drag.turned += d;
          delta = drag.turned / sweep * (hi - lo);
        }
      }
      const v = potSnap(s, drag.base + delta);
      if (v !== preview) {
        preview = v;
        view.update();
        if (prop(s, "write_mode", "release") === "continuous" && !prop(s, "confirm", false) && Date.now() - lastSent >= 250) {
          lastSent = Date.now();
          command(view, "set", { value: v });
        }
      }
    });
    const end = () => {
      if (!drag) return;
      drag = null;
      if (preview !== null && preview !== current()) commit(preview, true);
      else { preview = null; view.update(); }
    };
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);
    canvas.addEventListener("contextmenu", (e) => e.preventDefault());

    view.draw = () => {
      if (!drag && preview !== null && (current() === preview || Date.now() - pendingSince > 3000)) preview = null;
      const ctx = getCtx(), { lo, hi } = potLimits(s), v = shown();
      const f = v === null ? 0 : Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
      const accent = isStale(s.tag) && preview === null ? STALE : prop(s, "color", "#3fa7ff");
      const changed = preview !== null && preview !== current();
      const ticks = Math.max(0, num(prop(s, "ticks", 10)) || 0);
      canvas.style.cursor = writable() ? "grab" : "default";
      canvas.title = !canWrite() ? "Il tuo utente può solo visualizzare" : "";
      ctx.textBaseline = "middle";
      if (kind === "slider") {
        const { head, capH, track: t } = sliderRects();
        if (vertical) {
          ctx.textAlign = "center";
          if (cap) { ctx.fillStyle = MUTED; ctx.font = "12px system-ui, sans-serif"; ctx.fillText(cap, s.width / 2, capH / 2); }
          if (showValue) {
            ctx.fillStyle = changed ? "#f5b041" : TEXT; ctx.font = `bold ${fs}px system-ui, sans-serif`;
            ctx.fillText(text(v), s.width / 2, capH + (head - capH) / 2);
          }
        } else {
          if (cap) { ctx.fillStyle = MUTED; ctx.font = "12px system-ui, sans-serif"; ctx.textAlign = "left"; ctx.fillText(cap, 0, head / 2); }
          if (showValue) {
            ctx.fillStyle = changed ? "#f5b041" : TEXT; ctx.font = `bold ${fs}px system-ui, sans-serif`;
            ctx.textAlign = cap ? "right" : "center"; ctx.fillText(text(v), cap ? s.width : s.width / 2, head / 2);
          }
        }
        const th = 8;
        let groove, pos, fill;
        if (vertical) {
          const cx = t.x + t.w / 2;
          groove = [cx - th / 2, t.y, th, t.h];
          pos = [cx, t.y + t.h - t.h * f];
          fill = [groove[0], pos[1], th, t.y + t.h - pos[1]];
        } else {
          const cy = t.y + t.h / 2;
          groove = [t.x, cy - th / 2, t.w, th];
          pos = [t.x + t.w * f, cy];
          fill = [groove[0], groove[1], pos[0] - t.x, th];
        }
        roundRect(ctx, ...groove, 4); ctx.fillStyle = "#141a1f"; ctx.fill(); ctx.strokeStyle = "#39424c"; ctx.lineWidth = 1; ctx.stroke();
        if (ticks) {
          ctx.strokeStyle = "#56606b"; ctx.beginPath();
          for (let i = 0; i <= ticks; i++) {
            const q = i / ticks, len = i % 5 === 0 ? 9 : 6;
            if (vertical) { const y = t.y + t.h - t.h * q; ctx.moveTo(groove[0] + th + 4, y); ctx.lineTo(groove[0] + th + len, y); }
            else { const x = t.x + t.w * q; ctx.moveTo(x, groove[1] + th + 4); ctx.lineTo(x, groove[1] + th + len); }
          }
          ctx.stroke();
        }
        if (fill[2] > 0 && fill[3] > 0) { roundRect(ctx, ...fill, 4); ctx.fillStyle = accent; ctx.fill(); }
        if (v !== null) {
          ctx.beginPath(); ctx.arc(pos[0], pos[1], H / 2, 0, 2 * Math.PI);
          ctx.fillStyle = "#2c343d"; ctx.fill(); ctx.lineWidth = 2; ctx.strokeStyle = drag ? "#ffffff" : "#d0d6dc"; ctx.stroke();
          ctx.beginPath(); ctx.arc(pos[0], pos[1], H / 5, 0, 2 * Math.PI); ctx.fillStyle = accent; ctx.fill();
        }
        ctx.fillStyle = MUTED; ctx.font = "10px system-ui, sans-serif";
        if (vertical) {
          ctx.textAlign = "center"; ctx.fillText(fmt(lo, decimals), s.width / 2, s.height - 7);
          ctx.fillText(fmt(hi, decimals), s.width / 2, head + 6);
        } else {
          ctx.textAlign = "left"; ctx.fillText(fmt(lo, decimals), 0, s.height - 7);
          ctx.textAlign = "right"; ctx.fillText(fmt(hi, decimals), s.width, s.height - 7);
        }
      } else {
        const g = knobGeo(), r = g.r - 4;
        if (cap) { ctx.fillStyle = MUTED; ctx.font = "12px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.fillText(cap, s.width / 2, 8); }
        const a0 = angleFor(0);
        ctx.lineCap = "round"; ctx.lineWidth = 8;
        ctx.strokeStyle = "#141a1f"; ctx.beginPath(); ctx.arc(g.cx, g.cy, r, -a0, -a0 + sweep * Math.PI / 180); ctx.stroke();
        if (v !== null && f > 0) { ctx.strokeStyle = accent; ctx.beginPath(); ctx.arc(g.cx, g.cy, r, -a0, -a0 + sweep * f * Math.PI / 180); ctx.stroke(); }
        ctx.lineCap = "butt";
        if (ticks) {
          ctx.strokeStyle = "#56606b"; ctx.lineWidth = 1; ctx.beginPath();
          for (let i = 0; i <= ticks; i++) {
            const a = angleFor(i / ticks), r1 = g.r - 14, r2 = g.r - (i % 5 === 0 ? 20 : 17);
            ctx.moveTo(g.cx + r1 * Math.cos(a), g.cy - r1 * Math.sin(a)); ctx.lineTo(g.cx + r2 * Math.cos(a), g.cy - r2 * Math.sin(a));
          }
          ctx.stroke();
        }
        const body = g.r - 24;
        if (body > 6) {
          ctx.beginPath(); ctx.arc(g.cx, g.cy, body, 0, 2 * Math.PI);
          ctx.fillStyle = "#2c343d"; ctx.fill(); ctx.lineWidth = 2; ctx.strokeStyle = drag ? "#ffffff" : "#56606b"; ctx.stroke();
          if (v !== null) {
            const a = angleFor(f);
            ctx.strokeStyle = accent; ctx.lineWidth = 4; ctx.lineCap = "round"; ctx.beginPath();
            ctx.moveTo(g.cx + body * 0.25 * Math.cos(a), g.cy - body * 0.25 * Math.sin(a));
            ctx.lineTo(g.cx + body * 0.85 * Math.cos(a), g.cy - body * 0.85 * Math.sin(a)); ctx.stroke(); ctx.lineCap = "butt";
          }
        }
        ctx.fillStyle = MUTED; ctx.font = "10px system-ui, sans-serif"; ctx.textAlign = "center";
        for (const [q, label] of [[0, fmt(lo, decimals)], [1, fmt(hi, decimals)]]) {
          const a = angleFor(q);
          ctx.fillText(label, g.cx + (g.r + 2) * Math.cos(a), g.cy - (g.r + 2) * Math.sin(a) + 10);
        }
        if (showValue) {
          ctx.fillStyle = changed ? "#f5b041" : TEXT; ctx.font = `bold ${fs}px system-ui, sans-serif`;
          ctx.fillText(text(v), s.width / 2, g.valY + g.valH / 2);
        }
      }
      ctx.textAlign = "start";
    };
  }

  function canvasFor(view) {
    const canvas = el("canvas", "", view.node);
    view.resize = () => {
      const ratio = (window.devicePixelRatio || 1) * Math.max(1, currentScale());
      canvas.width = Math.round(view.spec.width * ratio);
      canvas.height = Math.round(view.spec.height * ratio);
      canvas.style.width = view.spec.width + "px";
      canvas.style.height = view.spec.height + "px";
      view.ratio = ratio;
      view.update && view.update();
    };
    view.resize();
    return () => {
      const ctx = canvas.getContext("2d");
      ctx.setTransform(view.ratio, 0, 0, view.ratio, 0, 0);
      ctx.clearRect(0, 0, view.spec.width, view.spec.height);
      return ctx;
    };
  }
  function currentScale() {
    const m = /scale\(([\d.]+)/.exec($("page").style.transform || "");
    return m ? parseFloat(m[1]) : 1;
  }
  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x, y, w, h, Math.max(0, Math.min(r, w / 2, h / 2)));
    else ctx.rect(x, y, w, h);
  }
  function shade(color, factor) {   // schiarisce (>1) o scurisce (<1) un colore #rrggbb
    const m = /^#?([0-9a-f]{6})$/i.exec(color || "");
    if (!m) return color;
    const n = parseInt(m[1], 16);
    const c = [n >> 16, (n >> 8) & 255, n & 255].map((v) => Math.max(0, Math.min(255, Math.round(factor > 1 ? v + (255 - v) * (factor - 1) : v * factor))));
    return `rgb(${c[0]},${c[1]},${c[2]})`;
  }

  // pulsante «trasparente»: solo area di click sopra un'immagine o un disegno, senza fondo né bordo;
  // il testo è solo l'etichetta scritta, lo stato attivo una velatura del suo colore
  function buttonText(s, b, text) {
    const transparent = Boolean(prop(s, "transparent", false));
    b.classList.toggle("transparent", transparent);
    b.textContent = transparent ? s.label || "" : text;
  }
  function buttonBackground(s, b, active, rest) {
    if (!prop(s, "transparent", false)) { b.style.background = b.disabled ? "" : active || rest; return; }
    b.style.background = active && !b.disabled ? `color-mix(in srgb, ${active} 35%, transparent)` : "";
  }

  const WIDGETS = {
    led(view) {
      const getCtx = canvasFor(view);
      view.draw = () => {
        const s = view.spec, ctx = getCtx();
        const on = Boolean(good(s.tag)) !== Boolean(prop(s, "invert", false));
        const color = isStale(s.tag) ? STALE : on ? prop(s, "on_color", "#2ecc40") : prop(s, "off_color", "#e74c3c");
        const d = Math.max(8, Math.min(s.width, s.height) - 8);
        const cx = 4 + d / 2, cy = s.height / 2;
        const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, d / 2);
        g.addColorStop(0, shade(color, 1.5));
        g.addColorStop(1, shade(color, 0.77));
        ctx.beginPath();
        ctx.arc(cx, cy, d / 2, 0, Math.PI * 2);
        ctx.fillStyle = g;
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "#111";
        ctx.stroke();
        if (caption(s) && s.width > d + 16) {
          ctx.fillStyle = TEXT;
          ctx.font = "13px system-ui, sans-serif";
          ctx.textBaseline = "middle";
          ctx.fillText(caption(s), d + 12, cy);
        }
      };
    },

    button(view) {
      const s = view.spec, b = el("button", "w-button", view.node);
      b.type = "button";
      buttonText(s, b, caption(s) || "Pulsante");
      if (prop(s, "font_size")) b.style.fontSize = prop(s, "font_size") + "pt";
      const mode = String(prop(s, "mode", "momentary")).toLowerCase();
      const meta = state.tags[s.tag];
      let pressed = false;
      const writable = () => canWrite() && meta && meta.writable;
      if (mode === "momentary") {
        b.addEventListener("pointerdown", async (e) => {
          if (!writable() || e.button !== 0) return;
          b.setPointerCapture(e.pointerId);
          pressed = true;
          view.update();
          await command(view, "press");
        });
        const release = () => {
          if (!pressed) return;
          pressed = false;
          view.update();
          command(view, "release");
        };
        b.addEventListener("pointerup", release);
        b.addEventListener("pointercancel", release);
        b.addEventListener("lostpointercapture", release);
        b.addEventListener("contextmenu", (e) => e.preventDefault());
      } else {
        b.addEventListener("click", async () => {
          if (!writable()) return;
          const text = prop(s, "confirm", "");
          if (text && !(await confirmDialog(text))) return;
          command(view, "click");
        });
      }
      view.draw = () => {
        b.disabled = !writable();
        b.title = !canWrite() ? "Il tuo utente può solo visualizzare" : !meta ? "Tag inesistente" : !meta.writable ? "Tag in sola lettura" : "";
        const active = pressed || (good(s.tag) === true || good(s.tag) === 1);
        buttonBackground(s, b, active ? prop(s, "on_color", "#2e86de") : null, "#3b4450");
      };
    },

    macro_button(view) {
      const s = view.spec, b = el("button", "w-button", view.node);
      b.type = "button";
      const macroId = prop(s, "macro", "");
      const macro = state.macros[macroId];
      buttonText(s, b, s.label || (macro ? macro.name : macroId) || "Macro");
      if (prop(s, "font_size")) b.style.fontSize = prop(s, "font_size") + "pt";
      if (s.tag) view.tags.push(s.tag);
      const key = macroId + (Object.keys(view.ctx.params).length ? "|" + Object.keys(view.ctx.params).sort().map((k) => `${k}=${view.ctx.params[k]}`).join("&") : "");
      b.addEventListener("click", async () => {
        if (!canWrite() || !macro) return;
        if (macro.confirm && !(await confirmDialog(macro.confirm))) return;
        command(view, "macro");
      });
      view.draw = () => {
        b.disabled = !canWrite() || !macro;
        b.title = !canWrite() ? "Il tuo utente può solo visualizzare" : !macro ? "Macro inesistente" : "";
        const running = state.runs.has(key);
        const on = s.tag && (good(s.tag) === true || good(s.tag) === 1);
        buttonBackground(s, b, running ? prop(s, "running_color", "#d68910") : on ? prop(s, "on_color", "#2e86de") : null, prop(s, "color", "#3b4450"));
      };
    },

    recipe_button(view) {
      const s = view.spec, b = el("button", "w-button", view.node);
      b.type = "button";
      const recipeId = prop(s, "recipe", "");
      const recipe = state.recipes[recipeId];
      const saving = String(prop(s, "action", "load")).toLowerCase() === "save";
      buttonText(s, b, s.label || `${saving ? "Salva" : "Carica"} ${recipe ? recipe.name : recipeId || "ricetta"}`);
      if (prop(s, "font_size")) b.style.fontSize = prop(s, "font_size") + "pt";
      b.addEventListener("click", () => {
        if (canWrite() && recipe) (saving ? saveRecipe : loadRecipe)(view, recipe);
      });
      view.draw = () => {
        b.disabled = !canWrite() || !recipe;
        b.title = !canWrite() ? "Il tuo utente può solo visualizzare" : !recipe ? "Ricetta inesistente" : "";
        buttonBackground(s, b, null, prop(s, "color", "#3b4450"));
      };
    },

    viewer_button(view) {
      const s = view.spec, b = el("button", "w-button", view.node);
      b.type = "button";
      const tab = prop(s, "view", "log") === "storico" ? "storico" : "log";
      buttonText(s, b, s.label || (tab === "storico" ? "Storico" : "Log"));
      if (prop(s, "font_size")) b.style.fontSize = prop(s, "font_size") + "pt";
      b.addEventListener("click", () => openViewer(tab, s.tag || ""));
      view.draw = () => buttonBackground(s, b, null, prop(s, "color", "#3b4450"));
    },

    page_button(view) {
      const s = view.spec, b = el("button", "w-button", view.node);
      b.type = "button";
      const target = prop(s, "page", "");
      const page = state.pages[target];
      buttonText(s, b, s.label || (page ? page.title : target) || "Pagina");
      if (prop(s, "font_size")) b.style.fontSize = prop(s, "font_size") + "pt";
      b.addEventListener("click", () => {
        if (!page) return;
        if (page.popup) command(view, "navigate");
        else showPage(target);       // cambio di pagina: non serve chiedere al server
      });
      view.draw = () => {
        b.disabled = !page;
        buttonBackground(s, b, target === state.page ? prop(s, "active_color", "#2e86de") : null, prop(s, "color", "#3b4450"));
      };
    },

    numeric_display(view) {
      const s = view.spec, box = el("div", "w-num", view.node);
      const cap = el("div", "w-caption", box);
      cap.textContent = caption(s);
      const value = el("div", "w-num-value", box);
      value.style.fontSize = prop(s, "font_size", 22) + "px";
      view.draw = () => {
        const v = tagValue(s.tag);
        value.textContent = v ? `${fmt(v[0], prop(s, "decimals", 1))} ${unitOf(s)}`.trim() : "—";
        value.style.color = isStale(s.tag) ? STALE : prop(s, "color", "#7fdbff");
      };
    },

    numeric_input(view) {
      const s = view.spec, box = el("form", "w-input", view.node);
      const meta = state.tags[s.tag] || {};
      if (caption(s)) el("div", "w-caption", box).textContent = caption(s) + (unitOf(s) ? ` [${unitOf(s)}]` : "");
      const row = el("div", "w-input-row", box);
      const updown = Boolean(prop(s, "updown", false));
      const down = updown ? el("button", "w-step", row) : null;
      const input = el("input", "", row);
      input.inputMode = "decimal";
      input.autocomplete = "off";
      const ok = el("button", "", row);
      ok.type = "submit";
      ok.textContent = "✓";
      const up = updown ? el("button", "w-step", row) : null;
      const lo = num(prop(s, "min", null)) ?? meta.min ?? null, hi = num(prop(s, "max", null)) ?? meta.max ?? null;
      const decimals = prop(s, "decimals", meta.integer ? 0 : 2);
      let editing = false;
      input.addEventListener("focus", () => { editing = true; input.select(); });
      input.addEventListener("blur", () => { editing = false; view.update(); });
      box.addEventListener("submit", async (e) => {
        e.preventDefault();
        const n = num(input.value);
        if (n === null) { toast(`«${input.value}» non è un numero`, true); return; }
        if ((lo !== null && n < lo) || (hi !== null && n > hi)) { toast(`Valore fuori range [${fmt(lo, decimals)}, ${fmt(hi, decimals)}]`, true); return; }
        if (await command(view, "set", { value: n })) { editing = false; input.blur(); }
      });
      const step = Math.abs(num(prop(s, "step", 1)) || 1);
      for (const [button, dir] of [[down, -1], [up, 1]]) {
        if (!button) continue;
        button.type = "button";
        button.textContent = dir > 0 ? "▲" : "▼";
        let timer = null, busy = false;
        const once = async () => {        // valore attuale ± passo, entro i limiti; lo controlla anche il server
          if (busy) return;
          const v = tagValue(s.tag);
          const base = v && v[1] ? num(v[0]) : null;
          let n = base === null ? Math.max(lo ?? 0, Math.min(hi ?? 0, 0)) : Math.round((base + dir * step) * 1e9) / 1e9;
          if (lo !== null) n = Math.max(lo, n);
          if (hi !== null) n = Math.min(hi, n);
          if (base !== null && n === base) return;
          busy = true;
          try { await command(view, "set", { value: n }); } finally { busy = false; }
        };
        const stop = () => { clearTimeout(timer); timer = null; };
        button.addEventListener("pointerdown", (e) => {   // tenuto premuto: si ripete
          if (button.disabled || e.button !== 0) return;
          button.setPointerCapture(e.pointerId);
          once();
          const repeat = (delay) => { timer = setTimeout(() => { once(); repeat(200); }, delay); };
          repeat(500);
        });
        for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) button.addEventListener(name, stop);
        button.addEventListener("contextmenu", (e) => e.preventDefault());
      }
      view.draw = () => {
        const writable = canWrite() && meta.writable;
        input.disabled = ok.disabled = !writable;
        if (up) up.disabled = down.disabled = !writable;
        input.title = !canWrite() ? "Il tuo utente può solo visualizzare" : lo !== null && hi !== null ? `da ${fmt(lo, decimals)} a ${fmt(hi, decimals)}` : "";
        if (!editing) {
          const v = tagValue(s.tag);
          input.value = v && v[0] !== null ? fmt(v[0], decimals) : "";
          input.style.color = isStale(s.tag) ? STALE : "";
        }
      };
    },

    text_input(view) {
      const s = view.spec, box = el("form", "w-input w-text-input", view.node);
      const meta = state.tags[s.tag] || {};
      if (caption(s)) el("div", "w-caption", box).textContent = caption(s);
      const row = el("div", "w-input-row", box);
      const input = el("input", "", row);
      input.type = prop(s, "password", false) ? "password" : "text";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.placeholder = prop(s, "placeholder", "") || "";
      input.style.textAlign = prop(s, "align", "left");
      input.style.fontSize = Math.max(6, prop(s, "font_size", 16)) + "px";
      input.style.fontWeight = prop(s, "bold", false) ? "bold" : "normal";
      const maxLength = Math.max(0, parseInt(prop(s, "max_length", 0), 10) || 0);
      if (maxLength) input.maxLength = maxLength;
      const ok = el("button", "", row);
      ok.type = "submit";
      ok.textContent = "✓";
      let editing = false;
      input.addEventListener("focus", () => { editing = true; input.select(); });
      input.addEventListener("blur", () => { editing = false; view.update(); });
      box.addEventListener("submit", async (e) => {
        e.preventDefault();
        const text = input.value;
        if (maxLength && text.length > maxLength) { toast(`Testo troppo lungo: massimo ${maxLength} caratteri`, true); return; }
        if (await command(view, "set", { value: text })) { editing = false; input.blur(); }
      });
      view.draw = () => {
        const writable = canWrite() && meta.writable;
        input.disabled = ok.disabled = !writable;
        input.title = !canWrite() ? "Il tuo utente può solo visualizzare" : maxLength ? `massimo ${maxLength} caratteri` : "";
        if (!editing) {
          const v = tagValue(s.tag);
          input.value = v && v[0] !== null && v[0] !== undefined ? String(v[0]) : "";
          input.style.color = isStale(s.tag) ? STALE : prop(s, "color", "#e6e6e6");
        }
      };
    },

    camera(view) { cameraView(view); },
    ais_targets(view) { aisTargets(view); },
    slider(view) { potentiometer(view, "slider"); },
    knob(view) { potentiometer(view, "knob"); },

    bar_gauge(view) {
      const getCtx = canvasFor(view);
      view.draw = () => {
        const s = view.spec, ctx = getCtx();
        const capH = caption(s) ? 16 : 0;
        if (capH) {
          ctx.fillStyle = MUTED; ctx.font = "12px system-ui, sans-serif"; ctx.textBaseline = "top";
          ctx.fillText(caption(s), 0, 1);
        }
        const x = 1, y = capH + 1, w = s.width - 2, h = s.height - capH - 2;
        roundRect(ctx, x, y, w, h, 3);
        ctx.fillStyle = "#141a1f"; ctx.fill();
        ctx.strokeStyle = "#39424c"; ctx.lineWidth = 1; ctx.stroke();
        const v = num(good(s.tag) ?? (tagValue(s.tag) || [])[0]);
        const lo = num(prop(s, "min", 0)) ?? 0, hi = num(prop(s, "max", 100)) ?? 100;
        const f = v === null || hi <= lo ? 0 : Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
        const vertical = String(prop(s, "orientation", "horizontal")).toLowerCase().startsWith("v");
        ctx.fillStyle = isStale(s.tag) ? STALE : prop(s, "color", "#3fa7ff");
        if (f > 0) {
          if (vertical) roundRect(ctx, x, y + h * (1 - f), w, h * f, 3);
          else roundRect(ctx, x, y, w * f, h, 3);
          ctx.fill();
        }
        const tv = tagValue(s.tag);
        if (prop(s, "show_value", true) && tv) {
          ctx.fillStyle = TEXT; ctx.font = "13px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
          ctx.fillText(`${fmt(tv[0], prop(s, "decimals", 1))} ${unitOf(s)}`.trim(), x + w / 2, y + h / 2);
          ctx.textAlign = "start";
        }
      };
    },

    text(view) {
      const s = view.spec, span = textBox(view, "left");
      view.draw = () => {
        let text = String(prop(s, "text", ""));
        if (text.includes("{")) {
          const v = tagValue(s.tag);
          text = text.replaceAll("{value}", v && v[0] !== null ? fmt(v[0], prop(s, "decimals", 1)) : "—").replaceAll("{unit}", unitOf(s));
        }
        span.textContent = text;
        span.style.color = s.tag && isStale(s.tag) ? STALE : prop(s, "color", TEXT);
      };
    },

    image(view) {
      const s = view.spec, img = el("img", "w-image", view.node);
      img.alt = "";
      img.draggable = false;
      if (prop(s, "file")) img.src = fileUrl(prop(s, "file"));
      img.style.objectFit = { contain: "contain", cover: "cover", stretch: "fill", center: "none" }[prop(s, "fit", "contain")] || "contain";
      img.style.opacity = String(num(prop(s, "opacity", 1)) ?? 1);
    },

    multistate(view) {
      const s = view.spec, box = el("div", "w-ms", view.node), span = el("span", "", box);
      span.style.fontSize = Math.max(4, prop(s, "font_size", 16)) + "px";
      span.style.fontWeight = prop(s, "bold", true) ? "bold" : "normal";
      if (prop(s, "font_family")) span.style.fontFamily = prop(s, "font_family");
      span.style.textAlign = prop(s, "align", "center");
      const bw = Math.max(0, prop(s, "border_width", 2) | 0);
      box.style.borderRadius = Math.max(0, prop(s, "radius", 4) | 0) + "px";
      const states = prop(s, "states", []);
      const stateValue = (raw) => {
        if (raw === null || raw === undefined || raw === "") return null;
        if (typeof raw === "boolean") return raw ? 1 : 0;
        const n = num(raw);
        return n !== null && Number.isInteger(n) ? n : null;
      };
      view.draw = () => {
        const v = tagValue(s.tag);
        let st = null;
        if (v && v[0] !== null) {
          const n = stateValue(v[0]);
          st = (n !== null && states.find((x) => x.value === n)) || states.find((x) => x.value === null) || null;
        }
        view.blinking = Boolean(st && st.blink);
        if (!st) {
          box.style.background = "#2b3036";
          box.style.border = `${Math.max(1, bw)}px solid ${STALE}`;
          box.style.backgroundImage = "none";
          box.style.opacity = "1";
          span.style.color = STALE;
          span.textContent = v && v[0] !== null ? "" : "—";
          return;
        }
        const stale = !v[1];
        box.style.opacity = stale ? "0.45" : st.blink && !state.blinkOn ? "0.25" : "1";
        box.style.backgroundColor = st.background || "transparent";
        box.style.border = bw && st.border_color ? `${bw}px solid ${st.border_color}` : "none";
        box.style.backgroundImage = st.image ? `url("${fileUrl(st.image)}")` : "none";
        box.style.backgroundSize = { contain: "contain", cover: "cover", stretch: "100% 100%", center: "auto" }[st.image_fit || "contain"] || "contain";
        span.style.color = stale ? STALE : st.color || "#ffffff";
        let text = String(st.text || "");
        if (text.includes("{")) {
          text = text.replaceAll("{value}", fmt(v[0], stateValue(v[0]) !== null ? 0 : 2)).replaceAll("{unit}", unitOf(s));
        }
        span.textContent = text;
      };
    },

    gauge(view) {
      const getCtx = canvasFor(view);
      const s = view.spec;
      const pointers = prop(s, "pointers", []);
      for (const p of pointers) if (p.tag) view.tags.push(p.tag);
      const lo = num(prop(s, "min", 0)) ?? 0;
      let hi = num(prop(s, "max", 100));
      if (hi === null || hi <= lo) hi = lo + 100;
      const sweep = Math.max(10, Math.min(360, num(prop(s, "sweep", 270)) ?? 270));
      const rotation = num(prop(s, "rotation", 0)) || 0;
      let major = num(prop(s, "major_step", null));
      if (major === null || major <= 0 || (hi - lo) / major > 200) major = niceStep(hi - lo, 6);
      let minor = num(prop(s, "minor_step", null));
      if (minor === null) minor = major / 5;
      const frac = (v) => Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
      const angle = (v) => 90 + sweep / 2 - frac(v) * sweep - rotation;
      const rad = (a) => (a * Math.PI) / 180;
      const showValue = prop(s, "show_value", true);
      const valueBox = sweep >= 200 ? [0.5, 0.82] : [0.14, 0.42];
      view.draw = () => {
        const ctx = getCtx();
        let ax = 4, ay = 4, aw = s.width - 8, ah = s.height - 8;
        const bg = prop(s, "background", "");
        if (bg) { roundRect(ctx, 0, 0, s.width, s.height, 6); ctx.fillStyle = bg; ctx.fill(); }
        let capH = 0;
        if (caption(s)) {
          capH = Math.max(12, Math.min(18, ah * 0.09));
          ctx.fillStyle = MUTED; ctx.font = `${Math.floor(capH * 0.85)}px system-ui, sans-serif`;
          ctx.textAlign = "center"; ctx.textBaseline = "middle";
          ctx.fillText(caption(s), ax + aw / 2, ay + capH / 2);
        }
        const legend = pointers.filter((p) => p.label);
        const legendH = legend.length ? Math.max(11, Math.min(15, ah * 0.07)) : 0;
        ay += capH + 2; ah -= capH + 2 + legendH + (legend.length ? 2 : 0);
        if (aw < 20 || ah < 20) return;
        // centro e raggio come nell'HMI
        const start = angle(lo);
        const angles = [start, start - sweep];
        for (let a = Math.floor((start - sweep) / 90) * 90; a <= start; a += 90) if (a >= start - sweep) angles.push(a);
        const xs = [0, ...angles.map((a) => Math.cos(rad(a)))], ys = [0, ...angles.map((a) => -Math.sin(rad(a)))];
        const hub = 0.18;
        const x0 = Math.min(...xs, -hub), x1 = Math.max(...xs, hub);
        const y0 = Math.min(...ys, -hub), y1 = Math.max(...ys, showValue ? valueBox[1] : hub);
        const r = Math.min(aw / (x1 - x0), ah / (y1 - y0));
        const cx = ax + (aw - (x1 - x0) * r) / 2 - x0 * r, cy = ay + (ah - (y1 - y0) * r) / 2 - y0 * r;
        const ring = r * 0.85, thick = Math.max(3, r * 0.09);
        const pt = (a, rr) => [cx + rr * Math.cos(rad(a)), cy - rr * Math.sin(rad(a))];
        const arc = (rr, a0, a1, color, width) => {   // da a0 ad a1 (gradi antiorari)
          ctx.beginPath();
          ctx.arc(cx, cy, rr, -rad(a0), -rad(a1), a1 > a0);
          ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineCap = "butt"; ctx.stroke();
        };
        const stale = isStale(s.tag);
        arc(ring, start, start - sweep, prop(s, "track_color", "#39424c"), thick);
        for (const [zlo, zhi, color] of prop(s, "zones", [])) {
          if (zhi > lo && zlo < hi) arc(ring, angle(Math.max(lo, zlo)), angle(Math.min(hi, zhi)), color, thick);
        }
        const style = String(prop(s, "style", "needle"));
        const tv = tagValue(s.tag);
        const value = tv ? num(tv[0]) : null;
        if ((style === "arc" || style === "needle_arc") && value !== null) {
          arc(ring, start, angle(value), stale ? STALE : prop(s, "arc_color", "#3fa7ff"), thick);
        }
        const scaleColor = prop(s, "scale_color", "#c8ced4");
        const inner = ring - thick / 2;
        const majors = ticks(lo, hi, major);
        ctx.strokeStyle = scaleColor;
        ctx.lineWidth = Math.max(1, r * 0.012);
        if (minor) for (const v of ticks(lo, hi, minor)) {
          if (majors.some((m) => Math.abs(v - m) < minor * 1e-6)) continue;
          const [px, py] = pt(angle(v), inner), [qx, qy] = pt(angle(v), inner - r * 0.06);
          ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(qx, qy); ctx.stroke();
        }
        ctx.lineWidth = Math.max(1.5, r * 0.025);
        for (const v of majors) {
          const [px, py] = pt(angle(v), inner), [qx, qy] = pt(angle(v), inner - r * 0.12);
          ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(qx, qy); ctx.stroke();
        }
        const sd = prop(s, "scale_decimals", null);
        const decimals = sd === null ? stepDecimals(major) : sd | 0;
        ctx.fillStyle = scaleColor;
        ctx.font = `${Math.max(7, Math.floor(r * 0.13))}px system-ui, sans-serif`;
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        majors.forEach((v, i) => {
          if (sweep >= 359.5 && i === majors.length - 1 && majors.length > 1 && Math.abs(frac(v) - 1) < 1e-9) return;
          const [px, py] = pt(angle(v), inner - r * 0.27);
          ctx.fillText(fmt(v, decimals), px, py);
        });
        // indicatori aggiuntivi (sotto la lancetta principale)
        for (const p of pointers) {
          const pv = p.tag ? num(good(p.tag)) : p.value;
          if (pv === null || pv === undefined) continue;
          const a = angle(pv);
          ctx.fillStyle = ctx.strokeStyle = p.color;
          if (p.shape === "needle") { needle(ctx, cx, cy, a, r * 0.78, Math.max(2, r * 0.045), p.color); continue; }
          if (p.shape === "line") {
            const [ix, iy] = pt(a, ring - thick / 2 - r * 0.14), [ox, oy] = pt(a, ring + thick / 2 + r * 0.02);
            ctx.lineWidth = Math.max(2, r * 0.03); ctx.beginPath(); ctx.moveTo(ix, iy); ctx.lineTo(ox, oy); ctx.stroke();
            continue;
          }
          if (p.shape === "dot") {
            const [dx, dy] = pt(a, ring);
            ctx.beginPath(); ctx.arc(dx, dy, Math.max(3, thick * 0.6), 0, Math.PI * 2); ctx.fill();
            ctx.lineWidth = 1; ctx.strokeStyle = "#111"; ctx.stroke();
            continue;
          }
          const [tx, ty] = pt(a, ring + thick / 2), [bx, by] = pt(a, ring + thick / 2 + r * 0.12);
          const side = r * 0.06, nx = Math.sin(rad(a)) * side, ny = Math.cos(rad(a)) * side;
          ctx.beginPath(); ctx.moveTo(tx, ty); ctx.lineTo(bx + nx, by + ny); ctx.lineTo(bx - nx, by - ny); ctx.closePath(); ctx.fill();
        }
        if (showValue) {
          ctx.font = `bold ${Math.max(8, Math.floor(r * 0.2))}px system-ui, sans-serif`;
          ctx.fillStyle = stale ? STALE : TEXT;
          ctx.fillText(value === null ? "—" : `${fmt(value, prop(s, "decimals", 1))} ${unitOf(s)}`.trim(), cx, cy + r * (valueBox[0] + valueBox[1]) / 2);
        }
        if (style === "needle" || style === "needle_arc") {
          needle(ctx, cx, cy, angle(value !== null ? value : lo), r * 0.82, Math.max(3, r * 0.07), stale ? STALE : prop(s, "needle_color", "#e74c3c"));
          ctx.beginPath(); ctx.arc(cx, cy, Math.max(3, r * 0.08), 0, Math.PI * 2);
          ctx.fillStyle = "#5a6470"; ctx.fill(); ctx.lineWidth = 1; ctx.strokeStyle = "#111"; ctx.stroke();
        }
        if (legend.length) {
          ctx.font = `${Math.floor(legendH * 0.8)}px system-ui, sans-serif`;
          ctx.textAlign = "left";
          let lx = ax;
          const ly = s.height - 4 - legendH / 2;
          for (const p of legend) {
            const pv = p.tag ? num(good(p.tag)) : p.value;
            const text = `${p.label} ${pv === null || pv === undefined ? "—" : fmt(pv, prop(s, "decimals", 1))}`;
            ctx.fillStyle = p.color; ctx.fillRect(lx, ly - 4, 8, 8); lx += 11;
            ctx.fillStyle = MUTED; ctx.fillText(text, lx, ly); lx += ctx.measureText(text).width + 10;
          }
        }
        ctx.textAlign = "start";
      };
    },

    trend(view) {
      const getCtx = canvasFor(view);
      const s = view.spec;
      const series = prop(s, "series", []);
      const span = Math.max(10, num(prop(s, "span_s", 600)) || 600);
      const data = {};
      for (const se of series) { view.tags.push(se.tag); data[se.tag] = []; }
      let lastSeen = {};
      const load = async () => {
        try {
          const response = await fetch(`/api/history?seconds=${span}&tags=${encodeURIComponent(series.map((x) => x.tag).join(","))}`, { credentials: "same-origin" });
          if (!response.ok) return;
          const body = await response.json();
          for (const [name, points] of Object.entries(body.history || {})) {
            const live = data[name] || [];
            const first = live.length ? live[0][0] : Infinity;
            data[name] = points.filter((p) => p[0] < first).concat(live);
          }
          view.update();
        } catch (e) { /* storico non disponibile: solo valori in diretta */ }
      };
      load();
      view.draw = () => {
        const now = serverNow();
        for (const se of series) {
          const v = tagValue(se.tag);
          const n = v && v[1] ? num(v[0]) : null;
          const ts = v && v[2] ? v[2] : null;
          if (n !== null && ts && ts !== lastSeen[se.tag]) { data[se.tag].push([ts, n]); lastSeen[se.tag] = ts; }
          const arr = data[se.tag];
          while (arr.length > 2 && arr[1][0] < now - span) arr.shift();
        }
        const ctx = getCtx();
        const W = s.width, H = s.height;
        roundRect(ctx, 0, 0, W, H, 4);
        ctx.fillStyle = prop(s, "background", "#141a1f"); ctx.fill();
        const legendH = prop(s, "show_legend", true) ? 16 : 0;
        const capH = s.label ? 16 : 0;
        ctx.font = "11px system-ui, sans-serif"; ctx.textBaseline = "middle";
        if (capH) { ctx.fillStyle = MUTED; ctx.fillText(s.label, 6, 9); }
        let ymin = num(prop(s, "y_min", null)), ymax = num(prop(s, "y_max", null));
        if (ymin === null || ymax === null) {
          let a = Infinity, b = -Infinity;
          for (const se of series) for (const [, v] of data[se.tag]) { a = Math.min(a, v); b = Math.max(b, v); }   // compreso il valore che entra da sinistra
          if (!Number.isFinite(a)) { a = 0; b = 100; }
          if (a === b) { a -= 1; b += 1; }
          const pad = (b - a) * 0.05;
          if (ymin === null) ymin = a - pad;
          if (ymax === null) ymax = b + pad;
        }
        if (ymax <= ymin) ymax = ymin + 1;
        const left = 46, right = W - 8, top = capH + 6, bottom = H - legendH - 18;
        if (right - left < 20 || bottom - top < 20) return;
        const X = (t) => left + ((t - (now - span)) / span) * (right - left);
        const Y = (v) => bottom - ((v - ymin) / (ymax - ymin)) * (bottom - top);
        const step = niceStep(ymax - ymin, 5), dec = stepDecimals(step);
        ctx.strokeStyle = "#2b3138"; ctx.lineWidth = 1; ctx.fillStyle = MUTED; ctx.textAlign = "right";
        for (const v of ticks(ymin, ymax, step)) {
          ctx.beginPath(); ctx.moveTo(left, Y(v)); ctx.lineTo(right, Y(v)); ctx.stroke();
          ctx.fillText(fmt(v, dec), left - 4, Y(v));
        }
        ctx.textAlign = "center";
        const tstep = niceTime(span);
        for (let t = Math.ceil((now - span) / tstep) * tstep; t <= now; t += tstep) {
          ctx.beginPath(); ctx.moveTo(X(t), top); ctx.lineTo(X(t), bottom); ctx.stroke();
          const d = new Date(t * 1000);
          ctx.fillText(d.toLocaleTimeString([], span > 3600 ? { hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit", second: "2-digit" }), X(t), bottom + 9);
        }
        ctx.save();
        ctx.beginPath(); ctx.rect(left, top, right - left, bottom - top); ctx.clip();
        ctx.lineWidth = num(prop(s, "line_width", 1.5)) || 1.5;
        for (const se of series) {
          const arr = data[se.tag];
          if (!arr.length) continue;
          ctx.strokeStyle = se.color; ctx.beginPath();
          arr.forEach(([t, v], i) => {     // a gradini, come i valori di un PLC
            if (i === 0) ctx.moveTo(X(t), Y(v));
            else { ctx.lineTo(X(t), Y(arr[i - 1][1])); ctx.lineTo(X(t), Y(v)); }
          });
          ctx.lineTo(X(now), Y(arr[arr.length - 1][1]));
          ctx.stroke();
        }
        ctx.restore();
        if (!series.some((se) => data[se.tag].length)) {
          ctx.fillStyle = MUTED; ctx.textAlign = "center";
          ctx.fillText(series.length ? "Nessun dato nell'intervallo: in attesa dei valori" : "Nessuna serie", (left + right) / 2, (top + bottom) / 2);
        }
        if (legendH) {
          ctx.textAlign = "left";
          let lx = left;
          for (const se of series) {
            const v = tagValue(se.tag);
            const unit = state.tags[se.tag] ? state.tags[se.tag].unit : "";
            const text = `${se.label || se.tag}: ${v ? fmt(v[0], 2) : "—"} ${unit || ""}`.trim();
            ctx.fillStyle = se.color; ctx.fillRect(lx, H - 12, 10, 3); lx += 14;
            ctx.fillStyle = TEXT; ctx.fillText(text, lx, H - 10); lx += ctx.measureText(text).width + 14;
          }
        }
        ctx.textAlign = "start";
      };
      const timer = setInterval(() => view.update(), 1000);
      const destroy = view.destroy;
      view.destroy = () => { clearInterval(timer); destroy(); };
    },

    clock(view) {
      const s = view.spec, span = textBox(view, "center");
      const pattern = String(prop(s, "text", "{date} {time}"));
      view.draw = () => {
        span.textContent = formatClock(pattern, new Date(serverNow() * 1000));
        span.style.color = prop(s, "color", TEXT);
      };
      // al cambio del secondo, sull'orologio del server
      let timer = null;
      const tick = () => { view.update(); timer = setTimeout(tick, 1005 - Math.floor((serverNow() * 1000) % 1000)); };
      tick();
      const destroy = view.destroy;
      view.destroy = () => { clearTimeout(timer); destroy(); };
    },

    rect: shape, ellipse: shape, polygon: shape, line: shape,
  };

  // riquadro di testo con lo stile dell'oggetto Testo (anche per Data e ora)
  function textBox(view, align) {
    const s = view.spec, box = el("div", "w-text", view.node), span = el("span", "", box);
    if (prop(s, "font_family")) span.style.fontFamily = prop(s, "font_family");
    span.style.fontSize = Math.max(4, prop(s, "font_size", 14)) + "px";
    span.style.fontWeight = prop(s, "bold", false) ? "bold" : "normal";
    span.style.fontStyle = prop(s, "italic", false) ? "italic" : "normal";
    span.style.textDecoration = prop(s, "underline", false) ? "underline" : "none";
    span.style.textAlign = prop(s, "align", align);
    span.style.whiteSpace = prop(s, "wrap", true) ? "pre-wrap" : "pre";
    box.style.alignItems = { top: "flex-start", middle: "center", bottom: "flex-end" }[prop(s, "valign", "middle")] || "center";
    if (prop(s, "background")) box.style.background = prop(s, "background");
    if (prop(s, "border_color")) box.style.border = "1px solid " + prop(s, "border_color");
    return span;
  }

  // stessi segnaposto di hmi/widgets/clock.py; ora del server mostrata nel fuso del browser
  const WEEKDAYS = ["domenica", "lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato"];
  const MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"];
  function isoWeek(d) {
    const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
    const day = t.getUTCDay() || 7;
    t.setUTCDate(t.getUTCDate() + 4 - day);
    return Math.ceil(((t - Date.UTC(t.getUTCFullYear(), 0, 1)) / 86400000 + 1) / 7);
  }
  function formatClock(pattern, d) {
    const p2 = (n) => String(n).padStart(2, "0");
    const v = {
      date: `${p2(d.getDate())}/${p2(d.getMonth() + 1)}/${d.getFullYear()}`,
      time: `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`,
      hm: `${p2(d.getHours())}:${p2(d.getMinutes())}`,
      weekday: WEEKDAYS[d.getDay()], day: p2(d.getDate()), month: p2(d.getMonth() + 1), month_name: MONTHS[d.getMonth()],
      year: String(d.getFullYear()), hour: p2(d.getHours()), minute: p2(d.getMinutes()), second: p2(d.getSeconds()), week: String(isoWeek(d)),
    };
    return pattern.replace(/\{(date|time|hm|weekday|day|month_name|month|year|hour|minute|second|week)\}/g, (_, k) => v[k]);
  }

  function needle(ctx, cx, cy, a, length, width, color) {
    const rad = (a * Math.PI) / 180;
    const tx = cx + length * Math.cos(rad), ty = cy - length * Math.sin(rad);
    const nx = Math.sin(rad) * width / 2, ny = Math.cos(rad) * width / 2;
    const bx = cx - length * 0.12 * Math.cos(rad), by = cy + length * 0.12 * Math.sin(rad);
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.moveTo(tx, ty); ctx.lineTo(bx + nx, by + ny); ctx.lineTo(bx - nx, by - ny); ctx.closePath(); ctx.fill();
  }

  function niceStep(span, target) {
    if (!(span > 0) || !Number.isFinite(span)) return 1;
    const raw = span / target, mag = 10 ** Math.floor(Math.log10(raw));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * mag >= raw) return m * mag;
    return 10 * mag;
  }
  function stepDecimals(step) {
    for (let d = 0; d < 5; d++) { const x = step * 10 ** d; if (Math.abs(x - Math.round(x)) < 1e-6) return d; }
    return 4;
  }
  function ticks(lo, hi, step) {
    if (!(step > 0) || hi <= lo || (hi - lo) / step > 200) return [];
    const out = [];
    for (let n = Math.ceil(lo / step - 1e-9); n * step <= hi + step * 1e-9; n++) out.push(Math.round(n * step * 1e10) / 1e10 + 0);   // + 0: niente «-0»
    return out;
  }
  function niceTime(span) {
    for (const s of [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400]) if (span / s <= 6) return s;
    return 86400 * Math.ceil(span / 86400 / 6);
  }
  function fraction(value, lo, hi) {
    const v = num(value), a = num(lo), b = num(hi);
    if (v === null || a === null || b === null || a === b) return null;
    return Math.max(0, Math.min(1, (v - a) / (b - a)));
  }
  function colorLevel(levels, value) {
    const v = num(value);
    const valid = (levels || []).filter((l) => l && num(l.value) !== null).sort((a, b) => num(a.value) - num(b.value));
    if (v === null || !valid.length) return null;
    let chosen = valid[0];
    for (const l of valid) if (v >= num(l.value)) chosen = l;
    return chosen;
  }

  // forme grafiche con animazioni (SVG)
  function shape(view) {
    const s = view.spec;
    const anim = (s.props && s.props.anim) || {};
    for (const entry of Object.values(anim)) if (entry && entry.tag) view.tags.push(entry.tag);
    const root = svg("svg", { width: s.width, height: s.height }, view.node);
    const touch = anim.touch || {};
    const touchable = Boolean(touch.macro || touch.page);
    // come nell'HMI: si clicca solo dentro la forma (anche trasparente); fuori, e sulle forme senza
    // tocco, il click va agli oggetti sotto
    view.node.style.pointerEvents = "none";
    if (touchable) {
      view.node.classList.add("touch");
      root.addEventListener("click", async () => {
        if (touch.page) {
          const page = state.pages[touch.page];
          if (page && !page.popup) showPage(touch.page); else command(view, "navigate");
        } else if (touch.macro) {
          const macro = state.macros[touch.macro];
          if (!canWrite()) { toast("Il tuo utente può solo visualizzare", true); return; }
          if (macro && macro.confirm && !(await confirmDialog(macro.confirm))) return;
          command(view, "macro");
        }
      });
    }
    const animValue = (key) => {
      const entry = anim[key];
      if (!entry || !entry.tag) return null;
      return good(entry.tag);
    };
    const lw = () => Math.max(0, num(prop(s, "line_width", s.type === "line" ? 4 : 2)) ?? 2);
    view.draw = () => {
      root.textContent = "";
      // geometria animata, relativa al riquadro dell'oggetto
      let x = 0, y = 0, w = s.width, h = s.height, angle = 0;
      for (const [key, horizontal] of [["width", true], ["height", false]]) {
        const e = anim[key] || {};
        const f = fraction(animValue(key), e.min ?? 0, e.max ?? 100);
        if (f === null) continue;
        const from = num(e.from) ?? 0, to = num(e.to ?? 100) ?? 0;
        const pct = from + f * (to - from);
        const anchor = String(e.anchor || (horizontal ? "left" : "top"));
        if (horizontal) {
          const nw = Math.max(1, (s.width * pct) / 100);
          x += { center: (s.width - nw) / 2, right: s.width - nw }[anchor] || 0; w = nw;
        } else {
          const nh = Math.max(1, (s.height * pct) / 100);
          y += { middle: (s.height - nh) / 2, bottom: s.height - nh }[anchor] || 0; h = nh;
        }
      }
      for (const key of ["x", "y"]) {
        const e = anim[key] || {};
        const f = fraction(animValue(key), e.min ?? 0, e.max ?? 100);
        if (f !== null) { const off = f * (num(e.offset ?? 100) ?? 0); if (key === "x") x += off; else y += off; }
      }
      const re = anim.rotation || {};
      const fr = fraction(animValue("rotation"), re.min ?? 0, re.max ?? 100);
      if (fr !== null) { const a0 = num(re.from) ?? 0, a1 = num(re.to ?? 360) ?? 0; angle = a0 + fr * (a1 - a0); }
      const px = x + w * (num(re.cx) ?? 0.5), py = y + h * (num(re.cy) ?? 0.5);
      // colori
      let fill = s.type === "line" ? null : prop(s, "fill", null);
      let line = prop(s, "line", null);
      let blink = false;
      const ce = anim.color;
      if (ce && ce.tag) {
        const level = colorLevel(ce.levels, animValue("color"));
        if (!level) { fill = fill ? STALE : null; line = line ? STALE : null; }
        else {
          if (level.fill && s.type !== "line") fill = cssColor(level.fill);
          if (level.line) line = cssColor(level.line);
          blink = Boolean(level.blink);
        }
      }
      view.blinking = blink;
      const opacity = Math.max(0, Math.min(1, num(prop(s, "opacity", 1)) ?? 1)) * (blink && !state.blinkOn ? 0.25 : 1);
      const g = svg("g", { opacity, transform: angle ? `rotate(${angle} ${px} ${py})` : null }, root);
      const width = lw();
      const arrow = s.type === "line" ? String(prop(s, "arrow", "none")) : "none";
      const pad = s.type === "line" && arrow !== "none" ? Math.max(1, width) * 1.5 : line ? width / 2 : 0;
      const rx = x + pad, ry = y + pad, rw = Math.max(0, w - 2 * pad), rh = Math.max(0, h - 2 * pad);
      const points = (prop(s, "points", []) || []).map(([a, b]) => [rx + a * rw, ry + b * rh]);
      const closed = s.type === "polygon" && prop(s, "closed", true);
      const makePath = (parent, attrs) => {
        if (s.type === "rect") {
          const r = Math.max(0, prop(s, "radius", 0) | 0);
          return svg("rect", { x: rx, y: ry, width: rw, height: rh, rx: r, ry: r, ...attrs }, parent);
        }
        if (s.type === "ellipse") return svg("ellipse", { cx: rx + rw / 2, cy: ry + rh / 2, rx: rw / 2, ry: rh / 2, ...attrs }, parent);
        if (points.length < 2) return null;
        return svg(closed ? "polygon" : "polyline", { points: points.map((p) => p.join(",")).join(" "), ...attrs }, parent);
      };
      const stroke = line && width > 0 ? line : "none";
      const dash = { dash: `${width * 4} ${width * 2}`, dot: `${width} ${width * 2}`, dashdot: `${width * 4} ${width * 2} ${width} ${width * 2}` }[prop(s, "line_style", "solid")];
      makePath(g, { fill: fill || "none", stroke: "none" });
      const fe = anim.fill;
      if (fe) {
        const f = fraction(animValue("fill"), fe.min ?? 0, fe.max ?? 100);
        if (f) {
          const id = "c" + Math.random().toString(36).slice(2);
          const clip = svg("clipPath", { id }, svg("defs", {}, g));
          const dir = String(fe.direction || "up");
          const cr = dir === "up" ? [rx, ry + rh * (1 - f), rw, rh * f] : dir === "down" ? [rx, ry, rw, rh * f]
            : dir === "right" ? [rx, ry, rw * f, rh] : [rx + rw * (1 - f), ry, rw * f, rh];
          svg("rect", { x: cr[0], y: cr[1], width: cr[2], height: cr[3] }, clip);
          makePath(g, { fill: cssColor(fe.color) || "#3fa7ff", stroke: "none", "clip-path": `url(#${id})` });
        }
      }
      makePath(g, { fill: "none", stroke, "stroke-width": width, "stroke-dasharray": dash || null, "stroke-linejoin": "round", "stroke-linecap": "round" });
      if (touchable) {
        const filled = s.type !== "line" && (s.type !== "polygon" || closed);
        makePath(g, { class: "hit", fill: "none", stroke: "transparent", "stroke-width": Math.max(12, width + 6),
          "stroke-linejoin": "round", "stroke-linecap": "round", "pointer-events": filled ? "all" : "stroke" });
      }
      if (arrow !== "none" && line && points.length >= 2) {
        const size = Math.max(6, width * 3);
        const ends = [];
        if (arrow === "end" || arrow === "both") ends.push([points[points.length - 2], points[points.length - 1]]);
        if (arrow === "start" || arrow === "both") ends.push([points[1], points[0]]);
        for (const [before, tip] of ends) {
          const a = Math.atan2(tip[1] - before[1], tip[0] - before[0]);
          const l = [tip[0] - size * Math.cos(a - 0.45), tip[1] - size * Math.sin(a - 0.45)];
          const r = [tip[0] - size * Math.cos(a + 0.45), tip[1] - size * Math.sin(a + 0.45)];
          svg("polygon", { points: [tip, l, r].map((p) => p.join(",")).join(" "), fill: line }, g);
        }
      }
    };
  }

  // ---- avvio -------------------------------------------------------------------------------------
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  (async () => {
    try {
      const { status, data } = await api("/api/session");
      if (status === 200) await startSession(data);
      else showLogin("");
    } catch (e) {
      showLogin("Servizio non raggiungibile");
    }
  })();
})();
