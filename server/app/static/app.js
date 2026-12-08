"use strict";
const $ = id => document.getElementById(id);
const S = { me: null, admin: null, adminTab: "rooms", room: null, dev: 0, learning: null };
const PRESETS = ["Ein/Aus", "Quelle", "Lauter", "Leiser", "Stumm", "Freeze", "Menü", "OK", "Hoch", "Runter", "Links", "Rechts", "Zurück"];

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const k in attrs || {}) {
    const v = attrs[k];
    if (v === undefined || v === null || v === false) continue;
    if (k === "on") for (const ev in v) e.addEventListener(ev, v[ev]);
    else if (k === "class") e.className = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) e.append(c);
  return e;
}
function status(msg, err) { const s = $("status"); s.textContent = msg || ""; s.classList.toggle("err", !!err); }

async function api(path, method = "GET", body) {
  const opt = { method, headers: { "X-Irhub": "1" }, cache: "no-store" };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch("/api/" + path, opt);
  if (r.status === 401) { location.href = "/login"; throw new Error("Nicht angemeldet"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || ("Fehler " + r.status));
  return j;
}
async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) status(okMsg); await route(true); return r; }
  catch (e) { status(e.message, true); }
}

function go(path) { history.pushState({}, "", path); route(); }
document.addEventListener("click", e => {
  const a = e.target.closest("a[data-link]");
  if (a && !e.ctrlKey && !e.metaKey) { e.preventDefault(); go(a.getAttribute("href")); }
});
window.addEventListener("popstate", () => route());

function renderNav() {
  const n = $("nav"); n.textContent = "";
  if (S.me && S.me.admin) n.append(el("a", { class: "btn small", href: "/admin", "data-link": true }, "Verwaltung"));
  n.append(el("a", { class: "btn small", href: "/logout" }, "Abmelden"));
}

async function route(keep) {
  if (!S.me) { S.me = await api("me"); renderNav(); }
  const p = location.pathname;
  try {
    if (S.me.setup_required) { viewSetup(); return; }
    if (p.startsWith("/raum/")) await viewRoom(decodeURIComponent(p.slice(6)), keep);
    else if (p === "/admin") await viewAdmin();
    else await viewRooms();
  } catch (e) { status(e.message, true); }
}

// ================================================================ Ersteinrichtung
function viewSetup() {
  document.title = "Ersteinrichtung – IR-Fernbedienung";
  const m = $("main"); m.textContent = "";
  const inp = el("input", { type: "text", id: "setupCode", autocomplete: "off", placeholder: "z. B. 1A2B-3C4D-5E6F", "aria-label": "Einrichtungscode" });
  const go = async () => {
    try { await api("setup", "POST", { code: inp.value }); S.me = null; status("Du bist jetzt Admin."); history.replaceState({}, "", "/admin"); route(); }
    catch (e) { status(e.message, true); }
  };
  inp.addEventListener("keydown", e => e.key === "Enter" && go());
  m.append(el("div", { class: "card", style: "max-width:520px" }, el("h2", {}, "Ersteinrichtung"),
    el("p", {}, "Es gibt noch keinen Admin. Den Einrichtungscode findest du im Log des Containers:"),
    el("p", {}, el("code", {}, "docker compose logs irhub | grep -A1 ERSTEINRICHTUNG")),
    el("div", { class: "row" }, inp, el("button", { class: "btn primary", on: { click: go } }, "Admin werden"))));
}

// ================================================================ Raumliste
async function viewRooms() {
  document.title = "IR-Fernbedienung";
  const rooms = await api("rooms");
  const m = $("main"); m.textContent = "";
  const search = el("input", { type: "search", placeholder: "Raum suchen …", "aria-label": "Raum suchen" });
  const grid = el("div", { class: "rooms" });
  const draw = () => {
    grid.textContent = "";
    const q = search.value.trim().toLowerCase();
    const list = rooms.filter(r => !q || r.name.toLowerCase().includes(q));
    for (const r of list) grid.append(el("a", { class: "roomtile", href: "/raum/" + r.slug, "data-link": true },
      el("b", {}, r.name),
      el("span", {}, el("i", { class: "dot" + (r.online ? " on" : ""), "aria-hidden": "true" }),
        r.has_blaster ? (r.online ? "bereit" : "Blaster offline") : "kein Blaster")));
    if (!list.length) grid.append(el("p", { class: "muted" }, rooms.length ? "Kein Raum gefunden." : "Noch keine Räume angelegt."));
  };
  search.addEventListener("input", draw);
  m.append(el("div", { class: "row" }, search), grid);
  draw();
  status(S.me.mqtt ? "" : "Achtung: Server ist nicht mit den Blastern verbunden (MQTT)", !S.me.mqtt);
}

// ================================================================ Raum-Fernbedienung
async function viewRoom(slug, keep) {
  const r = await api("rooms/" + encodeURIComponent(slug));
  S.room = r;
  document.title = r.name + " – IR-Fernbedienung";
  if (!keep || !r.devices.some(d => d.id === S.dev)) S.dev = r.devices.length ? r.devices[0].id : 0;
  const m = $("main"); m.textContent = "";
  m.append(el("div", { class: "row" }, el("a", { href: "/", "data-link": true }, "← Alle Räume"),
    el("h2", { style: "margin:0 0 0 8px;font-size:20px" }, r.name)));
  if (!r.devices.length) {
    m.append(el("div", { class: "empty" }, "Für diesen Raum sind noch keine Geräte eingerichtet."));
    return;
  }
  if (!r.online) m.append(el("div", { class: "offline", role: "alert" },
    r.blaster ? "Der Blaster in diesem Raum ist gerade offline. Ist er mit Strom versorgt?" : "Diesem Raum ist noch kein Blaster zugeordnet."));
  if (r.devices.length > 1) {
    const tabs = el("div", { class: "tabs", role: "tablist", style: "margin-top:14px" });
    for (const d of r.devices) tabs.append(el("button", { class: "tab", "aria-pressed": String(d.id === S.dev),
      on: { click: () => { S.dev = d.id; viewRoom(slug, true); } } }, d.name));
    m.append(tabs);
  }
  const dev = r.devices.find(d => d.id === S.dev);
  const grid = el("div", { class: "grid" });
  for (const b of dev.buttons) {
    const k = el("button", { class: "key", disabled: !b.learned || !r.online, title: b.learned ? "" : "noch nicht angelernt" }, b.name);
    k.addEventListener("click", async () => {
      k.classList.add("flash"); setTimeout(() => k.classList.remove("flash"), 180);
      if (navigator.vibrate) navigator.vibrate(15);
      try { await api("rooms/" + encodeURIComponent(slug) + "/send", "POST", { button: b.id }); status("„" + b.name + "“ gesendet"); }
      catch (e) { status(e.message, true); }
    });
    grid.append(k);
  }
  m.append(el("div", { class: "remote" }, el("h2", {}, dev.name), grid));
  if (!dev.buttons.some(b => b.learned)) m.append(el("p", { class: "empty" }, "Die Tasten dieses Geräts sind noch nicht angelernt."));
}

// ================================================================ Verwaltung
async function viewAdmin() {
  if (!S.me.admin) { status("Nur für Admins", true); return; }
  document.title = "Verwaltung – IR-Fernbedienung";
  S.admin = await api("admin/state");
  const A = S.admin;
  const m = $("main"); m.textContent = "";
  const tabs = [["rooms", "Räume"], ["models", "Gerätemodelle"], ["blasters", "Blaster"], ["users", "Nutzer"], ["log", "Protokoll"], ["backup", "Sicherung"]];
  m.append(el("div", { class: "admin-tabs" }, tabs.map(([k, t]) =>
    el("button", { class: "btn", "aria-pressed": String(S.adminTab === k), on: { click: () => { S.adminTab = k; viewAdmin(); } } }, t))));
  if (!A.mqtt) m.append(el("div", { class: "offline", role: "alert", style: "max-width:none" }, "Server ist nicht mit dem MQTT-Broker verbunden."));
  const view = { rooms: adminRooms, models: adminModels, blasters: adminBlasters, users: adminUsers, log: adminLog, backup: adminBackup }[S.adminTab];
  m.append(await view(A));
}

function blasterSelect(A, value, onchange, label) {
  const s = el("select", { "aria-label": label || "Blaster" });
  s.append(el("option", { value: "" }, "– kein Blaster –"));
  for (const b of A.blasters) s.append(el("option", { value: b.id, selected: b.id === value }, (b.online ? "● " : "○ ") + b.id));
  s.addEventListener("change", () => onchange(s.value));
  return s;
}

function adminRooms(A) {
  const box = el("div");
  const name = el("input", { type: "text", placeholder: "z. B. Raum 204 oder Physik 1", "aria-label": "Name des neuen Raums" });
  const add = () => name.value.trim() && act(() => api("admin/rooms", "POST", { name: name.value.trim() }), "Raum angelegt");
  name.addEventListener("keydown", e => e.key === "Enter" && add());
  box.append(el("div", { class: "card" }, el("h2", {}, "Neuer Raum"), el("div", { class: "row" }, name, el("button", { class: "btn primary", on: { click: add } }, "Anlegen"))));
  if (!A.rooms.length) box.append(el("p", { class: "empty" }, "Noch keine Räume."));
  for (const r of A.rooms) {
    const chips = el("div", { class: "chips" });
    for (const mo of A.models) {
      const cb = el("input", { type: "checkbox", checked: r.models.includes(mo.id) });
      cb.addEventListener("change", () => {
        const ids = A.models.filter(x => (x.id === mo.id ? cb.checked : r.models.includes(x.id))).map(x => x.id);
        act(() => api("admin/rooms/" + r.id, "PATCH", { models: ids }), "Gespeichert");
      });
      chips.append(el("label", {}, cb, mo.name));
    }
    if (!A.models.length) chips.append(el("span", { class: "muted" }, "Lege zuerst Gerätemodelle an."));
    const url = A.base_url + "/raum/" + r.slug;
    box.append(el("div", { class: "card" },
      el("div", { class: "row" }, el("h2", { style: "margin:0;flex:1" }, r.name),
        el("a", { class: "btn small", href: "/raum/" + r.slug, "data-link": true }, "Öffnen"),
        el("button", { class: "btn small", on: { click: () => { const n = prompt("Neuer Name:", r.name); n && act(() => api("admin/rooms/" + r.id, "PATCH", { name: n })); } } }, "Umbenennen"),
        el("button", { class: "btn small danger", on: { click: () => confirm("Raum „" + r.name + "“ löschen?") && act(() => api("admin/rooms/" + r.id, "DELETE"), "Raum gelöscht") } }, "Löschen")),
      el("p", { class: "muted", style: "margin:8px 0" }, "Adresse für den QR-Code: ", el("code", {}, url)),
      el("div", { class: "row", style: "margin:10px 0" }, el("span", {}, "Blaster:"),
        blasterSelect(A, r.blaster, v => act(() => api("admin/rooms/" + r.id, "PATCH", { blaster: v || null }), "Gespeichert"), "Blaster für " + r.name)),
      el("div", {}, el("p", { style: "margin:6px 0" }, "Geräte in diesem Raum:"), chips)));
  }
  return box;
}

// ---------------------------------------------------------------- Code ohne Anlernen eingeben
const CODE_FORMATS = {
  nec: { label: "NEC (Hex-Bytes)", ph: "32 CD 02 FD",
    help: "Steht bei vielen Beamern im Handbuch unter „IR-Codes“: Kundencode (Byte 1–2) und Tastencode (Byte 3–4). Zwei Bytes (Adresse, Befehl) gehen auch." },
  pronto: { label: "Pronto-Hex", ph: "0000 006D 0022 0002 0157 00AC 0015 0016 …",
    help: "Format der meisten Code-Datenbanken im Internet. Beginnt mit „0000“." },
  raw: { label: "Roh-Pulse (µs)", ph: "9000, -4500, 560, -560, 560, -1690, …",
    help: "Positive Zahlen = Licht an, negative = aus. Ohne Vorzeichen wird abwechselnd an/aus gelesen, beginnend mit an." },
};
function codeDialog(b, mo) {
  let fmt = localStorage.getItem("codeFormat") || "nec";
  if (!CODE_FORMATS[fmt]) fmt = "nec";
  const sel = el("select", { "aria-label": "Format" });
  for (const [k, f] of Object.entries(CODE_FORMATS)) sel.append(el("option", { value: k, selected: k === fmt }, f.label));
  const ta = el("textarea", { rows: "4", "aria-label": "Code", style: "width:100%;font-family:ui-monospace,monospace" });
  const help = el("p", { class: "muted", style: "margin:6px 0 0" });
  const msg = el("p", { role: "status", style: "min-height:1.4em;margin:8px 0" });
  const upd = () => { const f = CODE_FORMATS[sel.value]; ta.placeholder = f.ph; help.textContent = f.help; };
  sel.addEventListener("change", () => { localStorage.setItem("codeFormat", sel.value); upd(); });
  upd();
  const close = () => { ov.remove(); document.removeEventListener("keydown", esc); };
  const esc = e => { if (e.key === "Escape") close(); };
  const save = async () => {
    if (!ta.value.trim()) { msg.textContent = "Bitte einen Code eingeben."; return; }
    try {
      const r = await api("admin/buttons/" + b.id + "/code", "POST", { format: sel.value, value: ta.value });
      close(); status("„" + b.name + "“ gespeichert (" + r.pulses + " Pulse)." + (r.note || "") + " Mit „Testen“ ausprobieren."); await route(true);
    } catch (e) { msg.textContent = e.message; msg.style.color = "var(--bad)"; }
  };
  const ov = el("div", { class: "overlay show", role: "dialog", "aria-modal": "true", "aria-labelledby": "codeTitle" },
    el("div", { class: "dialog", style: "max-width:520px;text-align:left" },
      el("h3", { id: "codeTitle" }, "Code eingeben: " + mo.name + " – " + b.name),
      el("div", { class: "row", style: "margin-bottom:8px" }, el("span", {}, "Format:"), sel), ta, help, msg,
      el("div", { class: "row", style: "justify-content:flex-end" },
        el("button", { class: "btn", on: { click: close } }, "Abbrechen"),
        el("button", { class: "btn primary", on: { click: save } }, "Speichern"))));
  document.body.append(ov); document.addEventListener("keydown", esc); ta.focus();
}

function adminModels(A) {
  const box = el("div");
  let learnVia = localStorage.getItem("learnVia") || "";
  if (!A.blasters.some(b => b.id === learnVia)) learnVia = (A.blasters.find(b => b.online) || {}).id || "";
  const name = el("input", { type: "text", placeholder: "z. B. Epson EB-W49", "aria-label": "Name des neuen Gerätemodells" });
  const tpl = el("select", { "aria-label": "Vorlage für das Gerätemodell" });
  tpl.append(el("option", { value: "" }, "Ohne Vorlage – Codes anlernen oder eingeben"));
  for (const [k, n] of Object.entries(A.templates || {})) tpl.append(el("option", { value: k }, "Vorlage: " + n + " – Codes sind gleich drin"));
  const add = () => name.value.trim() && act(() => api("admin/models", "POST", tpl.value ? { name: name.value.trim(), template: tpl.value }
    : { name: name.value.trim(), buttons: ["Ein/Aus", "Quelle", "Freeze", "Lauter", "Leiser", "Stumm"] }), "Gerätemodell angelegt");
  name.addEventListener("keydown", e => e.key === "Enter" && add());
  box.append(el("div", { class: "card" }, el("h2", {}, "Neues Gerätemodell"),
    el("p", { class: "muted", style: "margin-top:0" }, "Codes gelten für alle Räume mit diesem Modell. Standard-Tasten werden gleich mit angelegt. Mit einer Vorlage braucht es weder Fernbedienung noch Anlernen."),
    el("div", { class: "row" }, name, tpl, el("button", { class: "btn primary", on: { click: add } }, "Anlegen")),
    el("div", { class: "row", style: "margin-top:12px" }, el("span", {}, "Anlernen und Testen über:"),
      blasterSelect(A, learnVia, v => { learnVia = v; localStorage.setItem("learnVia", v); }, "Blaster zum Anlernen"))));
  for (const mo of A.models) {
    const list = el("div", { class: "btnlist" });
    mo.buttons.forEach(b => {
      list.append(el("div", { class: "btnitem" },
        el("span", { class: "name" }, b.name),
        el("span", { class: "badge" + (b.learned ? " ok" : "") }, b.learned ? "angelernt" : "offen"),
        el("button", { class: "btn small primary", on: { click: () => learn(b, mo, learnVia) } }, b.learned ? "Neu anlernen" : "Anlernen"),
        el("button", { class: "btn small", on: { click: () => codeDialog(b, mo) } }, "Code eingeben"),
        b.learned ? el("button", { class: "btn small", on: { click: () => learnVia ? act(() => api("admin/test", "POST", { button: b.id, blaster: learnVia }), "„" + b.name + "“ über " + learnVia + " gesendet") : status("Erst einen Blaster wählen", true) } }, "Testen") : null,
        el("button", { class: "btn small", "aria-label": b.name + " nach oben", on: { click: () => act(() => api("admin/buttons/" + b.id, "PATCH", { move: -1 })) } }, "↑"),
        el("button", { class: "btn small", "aria-label": b.name + " nach unten", on: { click: () => act(() => api("admin/buttons/" + b.id, "PATCH", { move: 1 })) } }, "↓"),
        el("button", { class: "btn small", on: { click: () => { const n = prompt("Neuer Name:", b.name); n && act(() => api("admin/buttons/" + b.id, "PATCH", { name: n })); } } }, "Name"),
        el("button", { class: "btn small danger", "aria-label": b.name + " löschen", on: { click: () => confirm("Taste „" + b.name + "“ löschen?") && act(() => api("admin/buttons/" + b.id, "DELETE")) } }, "✕")));
    });
    const bn = el("input", { type: "text", maxlength: "32", placeholder: "Neue Taste", "aria-label": "Neue Taste für " + mo.name });
    const addB = n => n && act(() => api("admin/models/" + mo.id + "/buttons", "POST", { name: n }));
    bn.addEventListener("keydown", e => { if (e.key === "Enter") { addB(bn.value.trim()); } });
    const pre = el("div", { class: "chips", style: "margin-top:8px" });
    for (const p of PRESETS) if (!mo.buttons.some(b => b.name === p)) pre.append(el("button", { class: "btn small", on: { click: () => addB(p) } }, "+ " + p));
    const learned = mo.buttons.filter(b => b.learned).length;
    box.append(el("div", { class: "card" },
      el("div", { class: "row" }, el("h2", { style: "margin:0;flex:1" }, mo.name),
        el("span", { class: "muted" }, learned + " von " + mo.buttons.length + " angelernt"),
        el("button", { class: "btn small", on: { click: () => { const n = prompt("Neuer Name:", mo.name); n && act(() => api("admin/models/" + mo.id, "PATCH", { name: n })); } } }, "Umbenennen"),
        el("button", { class: "btn small danger", on: { click: () => confirm("Gerätemodell „" + mo.name + "“ mit allen Codes löschen? Es verschwindet aus allen Räumen.") && act(() => api("admin/models/" + mo.id, "DELETE"), "Gelöscht") } }, "Löschen")),
      list,
      el("div", { class: "row", style: "margin-top:10px" }, bn, el("button", { class: "btn", on: { click: () => addB(bn.value.trim()) } }, "Hinzufügen")),
      pre));
  }
  if (!A.models.length) box.append(el("p", { class: "empty" }, "Noch keine Gerätemodelle."));
  return box;
}

async function learn(b, mo, blaster) {
  if (!blaster) { status("Wähle oben zuerst einen Blaster zum Anlernen.", true); return; }
  try { await api("admin/learn", "POST", { button: b.id, blaster }); }
  catch (e) { status(e.message, true); return; }
  S.learning = b.id;
  $("learnIcon").className = "pulse wait";
  $("learnTitle").textContent = mo.name + ": „" + b.name + "“";
  $("learnText").textContent = "Richte die Fernbedienung auf den Blaster „" + blaster + "“ und drücke jetzt die Taste „" + b.name + "“.";
  $("learnClose").textContent = "Abbrechen";
  $("learnOv").classList.add("show"); $("learnClose").focus();
  const poll = async () => {
    if (S.learning !== b.id) return;
    try {
      const st = await api("admin/learn");
      if (!st.active) {
        S.learning = null;
        const ok = st.result && st.result.ok;
        $("learnIcon").className = "pulse " + (ok ? "done" : "fail");
        $("learnTitle").textContent = ok ? "Angelernt" : "Nicht angelernt";
        $("learnText").textContent = st.result ? st.result.msg : "Abgebrochen";
        $("learnClose").textContent = ok ? "Fertig" : "Schließen";
        if (ok) setTimeout(() => { if (!S.learning) $("learnOv").classList.remove("show"); }, 1300);
        route(true);
        return;
      }
    } catch (e) { /* weiter versuchen */ }
    setTimeout(poll, 500);
  };
  poll();
}
$("learnClose").addEventListener("click", () => {
  if (S.learning) { S.learning = null; api("admin/learn/cancel", "POST", {}).catch(() => {}); }
  $("learnOv").classList.remove("show");
});
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("learnOv").classList.contains("show")) $("learnClose").click(); });

function pairingCard(info, title) {
  const copy = (txt, btn) => { navigator.clipboard && navigator.clipboard.writeText(txt).then(() => { btn.textContent = "Kopiert"; }); };
  const row = (label, val) => { const b = el("button", { class: "btn small" }, "Kopieren"); b.addEventListener("click", () => copy(val, b));
    return el("div", { class: "row", style: "margin:6px 0" }, el("span", { style: "min-width:120px" }, label), el("code", { style: "word-break:break-all" }, val), b); };
  return el("div", { class: "card", style: "border-color:var(--accent)", role: "alert" },
    el("h2", {}, title),
    info.msg ? el("p", { style: "margin-top:0;color:var(--warn)" }, info.msg + ". Bitte von Hand eintragen:") : null,
    el("p", { style: info.msg ? "" : "margin-top:0" }, "Am Blaster BOOT kurz drücken (LED blinkt), seine Seite öffnen und unter „Zentraler Server“ eintragen:"),
    row("Server", info.server), row("Passwort", info.password),
    el("p", { class: "muted" }, "Das Passwort wird nur jetzt angezeigt. Geht es verloren, einfach ein neues erzeugen."));
}

// ---------------------------------------------------------------- QR-Code scannen
let jsqrLoading = null;
function loadJsQR() {
  if (window.jsQR) return Promise.resolve();
  if (!jsqrLoading) jsqrLoading = new Promise((ok, fail) => {
    const sc = el("script", { src: "/static/jsqr.min.js" }); sc.onload = ok; sc.onerror = () => fail(new Error("QR-Leser konnte nicht geladen werden"));
    document.head.append(sc);
  });
  return jsqrLoading;
}
function decodeCanvas(cv) {
  const ctx = cv.getContext("2d", { willReadFrequently: true });
  const img = ctx.getImageData(0, 0, cv.width, cv.height);
  const r = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "dontInvert" });
  return r ? r.data : null;
}
async function decodeImageFile(file) {
  await loadJsQR();
  const bmp = await createImageBitmap(file);
  for (const max of [1200, 800, 1800]) {   // verschiedene Größen helfen bei unscharfen Fotos
    const k = Math.min(1, max / Math.max(bmp.width, bmp.height));
    const cv = el("canvas"); cv.width = Math.round(bmp.width * k); cv.height = Math.round(bmp.height * k);
    cv.getContext("2d").drawImage(bmp, 0, 0, cv.width, cv.height);
    const code = decodeCanvas(cv); if (code) return code;
  }
  return null;
}

function openScanner() {
  let stream = null, stopped = false;
  const msg = el("p", { id: "scanMsg" }, "");
  const close = () => { stopped = true; if (stream) stream.getTracks().forEach(t => t.stop()); ov.remove(); document.removeEventListener("keydown", esc); };
  const esc = e => { if (e.key === "Escape") close(); };
  const found = code => {
    if (!/^IRB1:/.test(code)) { msg.textContent = "Das ist kein QR-Code eines IR-Blasters."; return false; }
    close(); pairCode(code); return true;
  };
  const video = el("video", { playsinline: true, muted: true, "aria-label": "Kamerabild" });
  const camBox = el("div", { class: "scanbox", hidden: true }, video, el("div", { class: "scanframe", "aria-hidden": "true" }));
  const photo = el("input", { type: "file", accept: "image/*", capture: "environment", style: "display:none" });
  photo.addEventListener("change", async () => {
    const f = photo.files[0]; if (!f) return;
    msg.textContent = "Lese QR-Code …";
    try { const c = await decodeImageFile(f); if (!c) msg.textContent = "Kein QR-Code erkannt. Bitte näher ran und scharf fotografieren."; else found(c); }
    catch (e) { msg.textContent = e.message; }
    photo.value = "";
  });
  const text = el("input", { type: "text", placeholder: "IRB1:…", "aria-label": "Code unter dem QR-Code", autocomplete: "off" });
  const textGo = () => text.value.trim() && found(text.value.trim());
  text.addEventListener("keydown", e => e.key === "Enter" && textGo());
  const ov = el("div", { class: "overlay show", role: "dialog", "aria-modal": "true", "aria-labelledby": "scanTitle" },
    el("div", { class: "dialog scan" },
      el("h3", { id: "scanTitle" }, "Blaster per QR-Code hinzufügen"),
      el("p", {}, "Am Blaster BOOT kurz drücken, seine Seite öffnen und den QR-Code unter „Zentraler Server“ scannen."),
      camBox, msg,
      el("div", { class: "row", style: "justify-content:center" },
        el("label", { class: "btn primary" }, "Foto aufnehmen …", photo),
        el("button", { class: "btn", on: { click: close } }, "Abbrechen")),
      el("details", { style: "margin-top:14px;text-align:left" }, el("summary", {}, "Code von Hand eingeben"),
        el("div", { class: "row", style: "margin-top:8px" }, text, el("button", { class: "btn", on: { click: textGo } }, "Koppeln")))));
  document.body.append(ov);
  document.addEventListener("keydown", esc);

  // Live-Kamera geht nur über HTTPS; sonst bleibt „Foto aufnehmen“
  if (!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) {
    msg.textContent = "Live-Kamera braucht HTTPS. Mit „Foto aufnehmen“ geht es trotzdem.";
    return;
  }
  (async () => {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
      if (stopped) { stream.getTracks().forEach(t => t.stop()); return; }
      video.srcObject = stream; await video.play(); camBox.hidden = false;
      msg.textContent = "QR-Code in den Rahmen halten …";
      const det = ("BarcodeDetector" in window) ? new window.BarcodeDetector({ formats: ["qr_code"] }) : null;
      if (!det) await loadJsQR();
      const cv = el("canvas");
      const tick = async () => {
        if (stopped) return;
        try {
          if (video.readyState >= 2) {
            let code = null;
            if (det) { const r = await det.detect(video); code = r.length ? r[0].rawValue : null; }
            else { const k = Math.min(1, 640 / video.videoWidth); cv.width = video.videoWidth * k; cv.height = video.videoHeight * k;
              cv.getContext("2d", { willReadFrequently: true }).drawImage(video, 0, 0, cv.width, cv.height); code = decodeCanvas(cv); }
            if (code && found(code)) return;
          }
        } catch (e) { /* nächstes Bild */ }
        setTimeout(tick, 200);
      };
      tick();
    } catch (e) { msg.textContent = "Kamera nicht verfügbar (" + e.name + "). Mit „Foto aufnehmen“ geht es trotzdem."; }
  })();
}

async function pairCode(code) {
  status("Kopple Blaster …");
  try {
    const r = await api("admin/blasters/pair", "POST", { code });
    if (r.ok) { S.flash = r.name + " ist gekoppelt. Er startet neu und ist gleich online."; status(S.flash); }
    else S.pairing = r;
    S.adminTab = "blasters"; await route(true);
  } catch (e) { status(e.message, true); }
}

// ---------------------------------------------------------------- Firmware
async function uploadFirmware(file) {
  status("Lade Firmware hoch …");
  try {
    const r = await fetch("/api/admin/firmware", { method: "POST", headers: { "X-Irhub": "1", "Content-Type": "application/octet-stream" }, body: file });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ("Fehler " + r.status));
    status("Firmware " + j.version + " für " + j.chip_name + " bereit. Jetzt die Blaster aktualisieren.");
    await route(true);
  } catch (e) { status(e.message, true); }
}

const OTA_LABEL = { "gesendet": "Update angefordert …", "läuft": "Update läuft …", "fertig": "aktualisiert", "Fehler": "Update fehlgeschlagen", "Zeitüberschreitung": "keine Rückmeldung" };
function fwCell(b, A) {
  const f = b.chip && A.firmwares[b.chip];
  const latest = f && f.version;
  const v = b.fw ? "Version " + b.fw : (b.online ? "Version 4 oder älter" : "unbekannt");
  const old = latest && b.fw !== latest;
  const ota = b.ota_state && OTA_LABEL[b.ota_state];
  const cls = { "fertig": "ok", "Fehler": "bad", "Zeitüberschreitung": "bad" }[b.ota_state] || "warn";
  return el("div", {}, el("span", {}, v), b.chip ? el("div", { class: "muted", style: "font-size:12px" }, A.chips[b.chip] || b.chip) : null, old && !ota ? el("span", { class: "badge warn", style: "margin-left:6px" }, "veraltet") : null,
    ota ? el("div", {}, el("span", { class: "badge " + cls }, ota)) : null);
}
function signal(rssi) {
  if (rssi === null || rssi === undefined || rssi === 0) return null;
  const q = rssi >= -60 ? "gut" : rssi >= -72 ? "mittel" : "schwach";
  return el("span", { class: "muted", title: rssi + " dBm" }, "WLAN " + q + " (" + rssi + " dBm)");
}

function renameBlaster(b, A) {
  const room = A.rooms.find(r => r.blaster === b.id);
  const suggestion = room ? room.slug.replace(/[^a-z0-9-]/g, "").slice(0, 31) : b.id;
  const n = prompt("Neuer Name für " + b.id + "\n(nur a–z, 0–9 und Bindestrich, 3–31 Zeichen). Unter diesem Namen ist er danach auch im Netzwerk erreichbar, z. B. " + suggestion + ".local", suggestion);
  if (!n || n.trim().toLowerCase() === b.id) return;
  act(() => api("admin/blasters/" + encodeURIComponent(b.id) + "/rename", "POST", { name: n.trim().toLowerCase() }),
    "Umbenannt. " + b.id + " startet neu und meldet sich gleich als " + n.trim().toLowerCase() + ".");
}

function adminBlasters(A) {
  const box = el("div");
  if (S.pairing) { box.append(pairingCard(S.pairing, "Zugang für " + S.pairing.name)); S.pairing = null; }
  if (S.flash) { box.append(el("div", { class: "card", style: "border-color:var(--ok)", role: "status" }, S.flash)); S.flash = null; }

  // Hinzufügen
  const name = el("input", { type: "text", placeholder: A.prefix + "1a2b3c", "aria-label": "Name des Blasters", autocomplete: "off" });
  const add = async () => {
    const n = name.value.trim().toLowerCase(); if (!n) return;
    try { S.pairing = await api("admin/blasters", "POST", { name: n }); await route(true); }
    catch (e) { status(e.message, true); }
  };
  name.addEventListener("keydown", e => e.key === "Enter" && add());
  box.append(el("div", { class: "card" }, el("h2", {}, "Blaster hinzufügen"),
    el("p", { class: "muted", style: "margin-top:0" }, "Am Blaster BOOT kurz drücken, seine Seite öffnen und den QR-Code scannen. Er wird dann automatisch eingerichtet."),
    el("div", { class: "row" }, el("button", { class: "btn primary", on: { click: openScanner } }, "QR-Code scannen")),
    el("details", { style: "margin-top:12px" }, el("summary", { class: "muted" }, "Ohne QR-Code (Firmware 4 oder Kamera geht nicht)"),
      el("div", { class: "row", style: "margin-top:10px" }, name, el("button", { class: "btn", on: { click: add } }, "Zugang erzeugen")))));

  // Firmware (je Chip-Typ eine aktuelle Datei)
  const fws = A.firmwares || {};
  const file = el("input", { type: "file", accept: ".bin", style: "display:none", "aria-label": "Firmware-Datei" });
  file.addEventListener("change", () => { const f = file.files[0]; if (f) uploadFirmware(f); file.value = ""; });
  const isOld = b => b.chip && fws[b.chip] && b.fw !== fws[b.chip].version;
  const ready = A.blasters.filter(b => isOld(b) && b.online && b.fw);
  const fwRows = Object.keys(fws).sort().map(c => el("p", { style: "margin:4px 0" },
    el("b", {}, fws[c].chip_name + ": Version " + fws[c].version),
    el("span", { class: "muted" }, " · " + Math.round(fws[c].size / 1024) + " KB · " + fws[c].uploaded_at + " von " + fws[c].uploaded_by)));
  box.append(el("div", { class: "card" }, el("h2", {}, "Firmware-Updates"),
    fwRows.length ? el("div", { style: "margin-bottom:10px" }, ...fwRows)
      : el("p", { class: "muted", style: "margin-top:0" }, "Noch keine Firmware hochgeladen. Update-Datei (…ota.bin, ab Version 5) wählen."),
    el("p", { class: "muted", style: "margin-top:0" }, "Der IR-Hub erkennt selbst, für welchen Blaster-Typ eine Datei ist, und schickt jedem nur die passende."),
    el("div", { class: "row" },
      el("label", { class: "btn" }, "Firmware hochladen …", file),
      fwRows.length ? el("button", { class: "btn primary", disabled: !ready.length, on: { click: async () => {
        if (!confirm(ready.length + " Blaster aktualisieren? Sie sind dabei ca. 1 Minute nicht erreichbar.")) return;
        try { const r = await api("admin/firmware/update-all", "POST", {}); status(r.started.length + " Updates gestartet" + (r.skipped.length ? ", " + r.skipped.length + " übersprungen (offline oder Firmware 4)" : "")); await route(true); }
        catch (e) { status(e.message, true); } } } }, ready.length ? "Alle aktualisieren (" + ready.length + ")" : "Alle aktuell") : null),
    A.blasters.some(b => b.online && !b.fw) ? el("p", { class: "muted" }, "Blaster mit Firmware 4 einmal von Hand über ihre Seite aktualisieren, danach geht es von hier aus.") : null));

  // Liste
  const room = {}; for (const r of A.rooms) if (r.blaster) room[r.blaster] = r.name;
  const tb = el("tbody");
  for (const b of A.blasters) {
    const busy = b.ota_state === "gesendet" || b.ota_state === "läuft";
    const canUpdate = isOld(b) && b.online && b.fw && !busy;
    tb.append(el("tr", {},
      el("td", {}, el("span", { class: "row" }, el("i", { class: "dot" + (b.online ? " on" : ""), "aria-hidden": "true" }), b.online ? "online" : "offline")),
      el("td", {}, el("code", {}, b.id), el("div", {}, b.ip ? el("span", { class: "muted" }, b.ip + " ") : null, signal(b.rssi))),
      el("td", {}, room[b.id] || el("span", { class: "muted" }, "–")),
      el("td", {}, fwCell(b, A)),
      el("td", { class: "muted" }, b.last_seen || "noch nie"),
      el("td", {}, el("div", { class: "row" },
        canUpdate ? el("button", { class: "btn small primary", on: { click: () => act(() => api("admin/blasters/" + encodeURIComponent(b.id) + "/update", "POST", {}), "Update für " + b.id + " gestartet") } }, "Aktualisieren") : null,
        el("button", { class: "btn small", on: { click: () => renameBlaster(b, A) } }, "Umbenennen"),
        el("button", { class: "btn small", on: { click: async () => { if (!confirm("Neues Passwort für " + b.id + " erzeugen? Das alte gilt sofort nicht mehr.")) return;
          try { S.pairing = await api("admin/blasters/" + encodeURIComponent(b.id) + "/password", "POST", {}); await route(true); } catch (e) { status(e.message, true); } } } }, "Neues Passwort"),
        el("button", { class: "btn small danger", on: { click: () => confirm("Blaster " + b.id + " entfernen? Sein Zugang wird gelöscht.") && act(() => api("admin/blasters/" + encodeURIComponent(b.id), "DELETE"), "Blaster entfernt") } }, "Entfernen")))));
  }
  box.append(el("div", { class: "card" }, el("h2", {}, "Blaster"),
    A.blasters.length ? el("div", { class: "tablebox" }, el("table", {}, el("thead", {}, el("tr", {}, ["Status", "Name", "Raum", "Firmware", "Zuletzt gesehen", ""].map(t => el("th", {}, t)))), tb))
      : el("p", { class: "empty" }, "Noch kein Blaster angelegt.")));
  return box;
}

async function adminUsers(A) {
  const users = await api("admin/users");
  const tb = el("tbody");
  for (const u of users) {
    const cb = el("input", { type: "checkbox", checked: !!u.admin, "aria-label": "Admin: " + (u.name || u.username) });
    cb.addEventListener("change", () => act(() => api("admin/users/" + encodeURIComponent(u.username), "PATCH", { admin: cb.checked }), "Gespeichert"));
    tb.append(el("tr", {}, el("td", {}, u.name || u.username, u.username === A.me ? el("span", { class: "muted" }, " (du)") : null),
      el("td", {}, el("code", {}, u.username)), el("td", {}, el("label", { class: "row" }, cb, "Admin")), el("td", { class: "muted" }, u.last_login || "")));
  }
  return el("div", { class: "card" }, el("h2", {}, "Nutzer"),
    el("p", { class: "muted", style: "margin-top:0" }, "Hier erscheint jede Person, die sich schon einmal über IServ angemeldet hat. Admins verwalten Räume, Geräte, Blaster und Nutzer."),
    el("div", { class: "tablebox" }, el("table", {}, el("thead", {}, el("tr", {}, ["Name", "IServ-Konto", "Rolle", "Zuletzt angemeldet"].map(t => el("th", {}, t)))), tb)));
}

async function adminLog() {
  const rows = await api("admin/log");
  const tb = el("tbody");
  for (const r of rows) tb.append(el("tr", {}, el("td", { class: "muted" }, r.ts), el("td", {}, r.user || ""), el("td", {}, r.room || ""), el("td", {}, r.action)));
  return el("div", { class: "card" }, el("h2", {}, "Protokoll"),
    rows.length ? el("div", { class: "tablebox" }, el("table", {}, el("thead", {}, el("tr", {}, ["Zeit", "Wer", "Raum", "Aktion"].map(t => el("th", {}, t)))), tb))
      : el("p", { class: "empty" }, "Noch keine Einträge."));
}

function adminBackup() {
  const file = el("input", { type: "file", accept: ".json,application/json", "aria-label": "Sicherungsdatei", style: "display:none" });
  file.addEventListener("change", async () => {
    const f = file.files[0]; if (!f) return;
    try { const data = JSON.parse(await f.text()); const r = await api("admin/import", "POST", data); status(r.added + " Gerätemodelle importiert"); }
    catch (e) { status("Import fehlgeschlagen: " + e.message, true); }
    file.value = "";
  });
  return el("div", { class: "card" }, el("h2", {}, "Sicherung"),
    el("p", { class: "muted", style: "margin-top:0" }, "Exportiert alle Gerätemodelle mit ihren Codes. Damit kannst du Codes sichern oder mit anderen Schulen teilen."),
    el("div", { class: "row" }, el("a", { class: "btn primary", href: "/api/admin/export", download: "irhub-geraete.json" }, "Gerätemodelle exportieren"),
      el("label", { class: "btn" }, "Datei importieren …", file)));
}

route();
setInterval(() => { if (!S.learning && location.pathname.startsWith("/raum/")) route(true); }, 10000);
// Blaster-Liste aktuell halten (Status, laufende Updates), solange kein Dialog offen ist
setInterval(() => {
  if (location.pathname !== "/admin" || S.adminTab !== "blasters" || S.learning || document.querySelector(".overlay.show")) return;
  if (document.activeElement && document.activeElement.tagName === "INPUT") return;
  const busy = S.admin && S.admin.blasters.some(b => b.ota_state === "gesendet" || b.ota_state === "läuft");
  if (busy || Date.now() % 15000 < 3000) route(true);
}, 3000);
