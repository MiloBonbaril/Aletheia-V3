// What all the tabs share: formats, calls to the daemon, icons, small pieces.
import { html, useState, useEffect, useRef } from "/web/vendor/htm-preact.module.js";

// ---------- formatting ----------

export const bytes = (n) => {
  if (!n) return "—";
  const units = ["o", "Ko", "Mo", "Go"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  const value = n < 10 && i > 0 ? n.toFixed(1).replace(".", ",") : Math.round(n);
  return `${value}\u00a0${units[i]}`;
};

export const percent = (n) => `${String(n).replace(".", ",")}\u00a0%`;

export const duration = (s) => {
  if (s == null) return "—";
  const two = (n) => String(n).padStart(2, "0");
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d) return `${d}\u00a0j ${two(h)}\u00a0h`;
  if (h) return `${h}\u00a0h ${two(m)}`;
  return `${m}\u00a0min ${two(Math.floor(s % 60))}`;
};

export const clock = (t) => new Date(t * 1000).toTimeString().slice(0, 8);
export const plural = (n, word) => `${n} ${word}${n > 1 ? "s" : ""}`;
export const fold = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

export const STATE_FR = {
  running: "Actif", stopped: "Arrêté", crashed: "En erreur",
  starting: "Démarrage", stopping: "Arrêt en cours", building: "Compilation",
};
export const isBusy = (s) => ["starting", "stopping", "building"].includes(s.status);

// ---------- storage ----------

/** A state that the browser keeps across a reload. `valid` filters an old value. */
export function useStored(key, initial, valid = () => true) {
  const [value, setValue] = useState(() => {
    try {
      const kept = JSON.parse(localStorage.getItem(key));
      return kept != null && valid(kept) ? kept : initial;
    } catch {
      return initial;  // a private window can refuse the read
    }
  });
  const set = (next) => {
    setValue(next);
    try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* not important */ }
  };
  return [value, set];
}

// The keys of the drafts that no file holds yet. The browser asks before it
// closes the page while one stays here.
export const unsaved = new Set();
export const markUnsaved = (key, dirty) => { if (dirty) unsaved.add(key); else unsaved.delete(key); };
window.addEventListener("beforeunload", (e) => { if (unsaved.size) e.preventDefault(); });

// ---------- toasts ----------

let toasts = [];
let tellToasts = () => {};
let toastId = 0;

export function toast(text, kind = "ok") {
  const id = ++toastId;
  toasts = [...toasts.slice(-3), { id, text, kind }];
  tellToasts(toasts);
  setTimeout(() => dismiss(id), kind === "err" ? 8000 : 2500);
}
const dismiss = (id) => { toasts = toasts.filter((t) => t.id !== id); tellToasts(toasts); };

export function Toasts() {
  const [list, setList] = useState(toasts);
  useEffect(() => { tellToasts = setList; }, []);
  return html`
    <div class="toasts" role="status" aria-live="polite">
      ${list.map((t) => html`
        <div key=${t.id} class=${`toast ${t.kind}`}>
          <span>${t.text}</span>
          <button class="icon-btn" aria-label="Fermer ce message" onClick=${() => dismiss(t.id)}><${Icon} name="x" /></button>
        </div>`)}
    </div>`;
}

// ---------- api ----------

/** POST a command. A failure is never silent: it gives a toast and `false`. */
export async function post(path) {
  try {
    const response = await fetch(path, { method: "POST" });
    if (response.ok) return true;
    toast(`Commande refusée : ${await response.text()}`, "err");
  } catch {
    toast("Le daemon ne répond pas. Vérifie que main.py tourne.", "err");
  }
  return false;
}
// `replace` names the services that the reader accepted to stop: they hold a
// device that the new one takes. The daemon stops no other one.
const path = (kind, name, action, replace = []) => (
  `/api/${kind}/${encodeURIComponent(name)}/${action}${replace.length ? `?replace=${replace.map(encodeURIComponent).join(",")}` : ""}`);
export const act = (name, action, replace) => post(path("services", name, action, replace));
export const actProfile = (name, action, replace) => post(path("profiles", name, action, replace));

const ALIVE = ["starting", "running", "stopping"];
/** The names of the services that hold the device of `s`: they cannot run with it. */
export const holders = (services, s) => (s.takes
  ? services.filter((o) => o.name !== s.name && o.takes === s.takes && ALIVE.includes(o.status)).map((o) => o.name)
  : []);
export const list = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} et ${names.at(-1)}`);

export async function copyText(text, what) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what} dans le presse-papiers`);
  } catch {
    toast("Le navigateur a refusé l'accès au presse-papiers", "err");
  }
}

// ---------- icons ----------

// Geometry in the style of Lucide (ISC license): 24 px box, 2 px round strokes.
const ICONS = {
  play: html`<path d="M7 4.5v15l12-7.5z" fill="currentColor" />`,
  swap: html`<path d="M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4" />`,
  stop: html`<rect x="6" y="6" width="12" height="12" rx="1.5" fill="currentColor" />`,
  restart: html`<path d="M21 12a9 9 0 1 1-2.64-6.36L21 8" /><path d="M21 3v5h-5" />`,
  build: html`<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94z" />`,
  x: html`<path d="M18 6 6 18M6 6l12 12" />`,
  search: html`<circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" />`,
  sun: html`<circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />`,
  moon: html`<path d="M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5a8.5 8.5 0 1 0 11 11z" />`,
  system: html`<rect x="3" y="4" width="18" height="12" rx="2" /><path d="M8 20h8M12 16v4" />`,
  copy: html`<rect x="9" y="9" width="12" height="12" rx="2" /><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />`,
  external: html`<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />`,
  plus: html`<path d="M12 5v14M5 12h14" />`,
  up: html`<path d="M12 19V5M6 11l6-6 6 6" />`,
  down: html`<path d="M12 5v14M6 13l6 6 6-6" />`,
  trash: html`<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" />`,
  wrap: html`<path d="M4 6h16M4 12h13a3 3 0 0 1 0 6h-4M15 15.5 12.5 18l2.5 2.5M4 18h4" />`,
  list: html`<path d="M4 6h16M4 12h16M4 18h16" />`,
  grid: html`<rect x="4" y="4" width="6.5" height="6.5" rx="1" /><rect x="13.5" y="4" width="6.5" height="6.5" rx="1" /><rect x="4" y="13.5" width="6.5" height="6.5" rx="1" /><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1" />`,
  services: html`<rect x="3" y="4" width="18" height="7" rx="2" /><rect x="3" y="13" width="18" height="7" rx="2" /><path d="M7 7.5h.01M7 16.5h.01" />`,
  chat: html`<path d="M21 12a8 8 0 0 1-8 8H4l2-3.2A8 8 0 1 1 21 12z" />`,
  avatar: html`<circle cx="12" cy="8" r="4" /><path d="M4 21a8 8 0 0 1 16 0" />`,
  kanban: html`<rect x="3" y="4" width="5" height="16" rx="1.5" /><rect x="9.5" y="4" width="5" height="10" rx="1.5" /><rect x="16" y="4" width="5" height="13" rx="1.5" />`,
  config: html`<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8zM14 3v5h5M9 13h6M9 17h4" />`,
};

export const Icon = ({ name }) => html`
  <svg class="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"
       stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;

// ---------- small pieces ----------

export const Status = ({ status }) => html`
  <span class=${`status-tag ${status}`}><i class=${`dot ${status}`}></i>${STATE_FR[status] || status}</span>`;

/** A group of exclusive choices. `options` is a list of [value, label, icon?]. */
export function Segmented({ label, options, value, onChange, iconOnly }) {
  return html`
    <div class="seg" role="group" aria-label=${label}>
      ${options.map(([key, name, icon]) => html`
        <button key=${key} type="button" aria-pressed=${value === key ? "true" : "false"}
                aria-label=${iconOnly ? name : undefined} title=${iconOnly ? name : undefined}
                onClick=${(e) => onChange(key, e.currentTarget)}>
          ${icon && html`<${Icon} name=${icon} />`}${!iconOnly && name}
        </button>`)}
    </div>`;
}

/**
 * Two clicks instead of a dialog box: the first one arms, the second one acts.
 * An embedded browser can refuse `confirm`, and the button would do nothing. It
 * disarms after 4 s, thus a forgotten armed button is not a trap.
 */
export function ConfirmButton({ children, confirm, onConfirm, disabled, class: cls = "", base = "btn" }) {
  const [armed, setArmed] = useState(false);
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);
  const click = (e) => {
    e.stopPropagation();
    clearTimeout(timer.current);
    if (armed) { setArmed(false); onConfirm(); return; }
    setArmed(true);
    timer.current = setTimeout(() => setArmed(false), 4000);
  };
  return html`
    <button type="button" class=${`${base} ${cls} ${armed ? "armed" : ""}`} disabled=${disabled} onClick=${click}>
      ${armed ? confirm : children}
    </button>`;
}

export const Empty = ({ title, children }) => html`
  <div class="empty"><span class="empty-mark" aria-hidden="true"></span>
    <p class="empty-title">${title}</p>${children}</div>`;
