// The console: the stream of the daemon, the top bar and the five tabs. There
// is no build step: the browser loads these modules as they are.
import {
  html, render, useState, useEffect, useRef, useCallback,
} from "/web/vendor/htm-preact.module.js";
import { Icon, Segmented, Toasts, Empty } from "/web/ui.js";
import { useTheme, setTheme } from "/web/theme.js";
import { ServicesTab } from "/web/services.js";
import { ChatTab } from "/web/chat.js";
import { AvatarTab } from "/web/avatar.js";
import { KanbanTab } from "/web/kanban.js";
import { ConfigTab } from "/web/config.js";
import { Palette } from "/web/palette.js";

const LOG_CAP = 2000;
const LOG_FLUSH_MS = 80;
const TABS = [
  ["services", "Services", "services"],
  ["chat", "Chat", "chat"],
  ["avatar", "Avatar", "avatar"],
  ["kanban", "Kanban", "kanban"],
  ["config", "Config", "config"],
];
const THEMES = [["system", "Thème du système", "system"], ["light", "Thème clair", "sun"], ["dark", "Thème sombre", "moon"]];

/** Join two lists of lines by sequence number, and keep the last LOG_CAP ones. */
const merge = (a, b) => {
  const known = new Set(b.map((l) => l.seq));
  return [...a.filter((l) => !known.has(l.seq)), ...b].sort((x, y) => x.seq - y.seq).slice(-LOG_CAP);
};

// The tab is in the address: a reload stays on it, and "Back" operates.
const tabOfHash = () => {
  const key = location.hash.slice(1);
  return TABS.some(([k]) => k === key) ? key : "services";
};
const go = (key) => { location.hash = key; };

const lastAnswer = (messages) => (
  messages.reduce((id, m) => (m.role === "aletheia" ? Math.max(id, m.id) : id), 0));

function useDaemon() {
  const [snap, setSnap] = useState(null);
  const [logs, setLogs] = useState({});
  const [chat, setChat] = useState([]);
  const [tickets, setTickets] = useState([]);
  const [online, setOnline] = useState(false);
  const [opened, setOpened] = useState(0);  // it grows at each connection of the stream
  const [heard, setHeard] = useState(null);  // the last answer that existed at the start

  useEffect(() => {
    // The lines wait here for a short time. A service that writes 500 lines at
    // its start then gives a few renders, not 500.
    let waiting = {};
    let timer = null;
    let uptime = 0;
    const flush = () => {
      const batch = waiting;
      waiting = {};
      timer = null;
      setLogs((prev) => {
        const next = { ...prev };
        for (const [name, lines] of Object.entries(batch)) next[name] = merge(next[name] || [], lines);
        return next;
      });
    };

    const source = new EventSource("/api/stream");
    source.onopen = () => {
      setOnline(true);
      setOpened((n) => n + 1);
      // Le tampon du daemon existe avant l'ouverture de l'onglet, et il a pu
      // grandir pendant une coupure: on le rattrape à chaque connexion.
      fetch("/api/chat").then((r) => r.json()).then((d) => {
        setChat(d.messages);
        setHeard((id) => id ?? lastAnswer(d.messages));
      }).catch(() => {});
    };
    source.onerror = () => setOnline(false);
    source.onmessage = (event) => {
      const payload = JSON.parse(event.data);
      if (payload.type === "state") {
        // Another daemon: its lines count from 1 again, thus the old ones go away.
        if (payload.daemon.uptime < uptime) { waiting = {}; setLogs({}); }
        uptime = payload.daemon.uptime;
        setSnap(payload);
      } else if (payload.type === "chat") {
        // Le daemon renvoie le message entier à chaque fragment: on remplace par id.
        setChat((prev) => (prev.some((m) => m.id === payload.message.id)
          ? prev.map((m) => (m.id === payload.message.id ? payload.message : m))
          : [...prev, payload.message]));
      } else if (payload.type === "tickets") {
        // Le daemon n'émet cet événement que lorsque le dossier a bougé.
        setTickets(payload.tickets);
      } else if (payload.type === "log") {
        (waiting[payload.service] = waiting[payload.service] || []).push(payload.line);
        if (!timer) timer = setTimeout(flush, LOG_FLUSH_MS);
      }
    };
    return () => { source.close(); clearTimeout(timer); };
  }, []);

  return { snap, logs, setLogs, chat, tickets, setTickets, online, opened, heard };
}

function App() {
  const { snap, logs, setLogs, chat, tickets, setTickets, online, opened, heard } = useDaemon();
  const [tab, setTab] = useState(tabOfHash);
  const [selected, setSelected] = useState(null);
  const [palette, setPalette] = useState(false);
  const [seen, setSeen] = useState(0);
  const filterRef = useRef(null);
  const theme = useTheme();

  useEffect(() => {
    const follow = () => setTab(tabOfHash());
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);

  // Backfill the buffer that the daemon already holds: for a newly opened
  // service, and after a cut of the stream.
  useEffect(() => {
    if (!selected || !opened) return;
    fetch(`/api/services/${encodeURIComponent(selected)}/logs`)
      .then((r) => r.json())
      .then((d) => setLogs((prev) => ({ ...prev, [selected]: merge(prev[selected] || [], d.lines) })))
      .catch(() => {});
  }, [selected, opened]);

  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPalette((p) => !p); return; }
      if (e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]")) return;
      if (e.target.closest && e.target.closest("input, textarea, select")) return;
      if (e.key === "/" && filterRef.current) { e.preventDefault(); filterRef.current.focus(); }
      if (e.key === "Escape") setSelected(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const crashed = snap ? snap.services.filter((s) => s.status === "crashed").length : 0;
  useEffect(() => {
    document.title = `${crashed ? `(${crashed} en erreur) ` : ""}Aletheia, terminal`;
  }, [crashed]);

  // A dot on the Chat tab when Aletheia spoke while another tab was open.
  const lastWord = lastAnswer(chat);
  useEffect(() => { if (tab === "chat") setSeen(lastWord); }, [tab, lastWord]);

  const openLogs = useCallback((name) => { go("services"); setSelected(name); }, []);
  const clearLogs = useCallback((name) => setLogs((prev) => ({ ...prev, [name]: [] })), []);

  const signal = {
    services: crashed > 0 && html`<i class="tab-dot err" title="Un service est en erreur"></i>`,
    chat: tab !== "chat" && heard != null && lastWord > Math.max(seen, heard) && html`<i class="tab-dot" title="Nouveau message"></i>`,
  };

  return html`
    <div class="shell">
      <header class="topbar">
        <a class="brand" href="#services" aria-label="Aletheia, accueil du terminal"></a>
        <nav class="tabs" aria-label="Onglets">
          ${TABS.map(([key, label, icon]) => html`
            <a key=${key} href=${`#${key}`} aria-current=${tab === key ? "page" : undefined}>
              <${Icon} name=${icon} /><span>${label}</span>${signal[key]}</a>`)}
        </nav>
        <div class="topbar-end">
          <button type="button" class="command" onClick=${() => setPalette(true)} disabled=${!snap} aria-label="Ouvrir la palette de commandes">
            <${Icon} name="search" /><span>Commandes</span><kbd>Ctrl K</kbd></button>
          <${Segmented} label="Thème" iconOnly options=${THEMES} value=${theme} onChange=${setTheme} />
        </div>
      </header>
      ${snap && !online && html`
        <p class="offline" role="alert">Connexion au daemon perdue. L'état affiché date de la coupure, la console se reconnecte toute seule.</p>`}
      ${!snap
        ? html`<div class="body"><main class="main"><${Empty} title="Connexion au daemon">
            <p>Si rien ne vient, lance <code>main.py</code> dans services/terminal.</p><//></main></div>`
        : tab === "config" ? html`<${ConfigTab} />`
        : tab === "kanban" ? html`<${KanbanTab} tickets=${tickets} setTickets=${setTickets} />`
        : tab === "chat" ? html`<${ChatTab} messages=${chat} connected=${(snap.chat || {}).connected} />`
        : tab === "avatar" ? html`<${AvatarTab} avatar=${snap.avatar} s=${snap.services.find((x) => x.name === snap.avatar.service)} />`
        : html`<${ServicesTab} snap=${snap} logs=${logs} clearLogs=${clearLogs} selected=${selected} select=${setSelected} filterRef=${filterRef} />`}
      ${palette && snap && html`<${Palette} snap=${snap} tabs=${TABS} go=${go} openLogs=${openLogs} onClose=${() => setPalette(false)} />`}
      <${Toasts} />
    </div>`;
}

render(html`<${App} />`, document.getElementById("app"));
