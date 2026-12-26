// The console: the stream of the daemon, the top bar and the five tabs. There
// is no build step: the browser loads these modules as they are.
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useCallback,
} from "/web/vendor/htm-preact.module.js";
import { Icon, Segmented, Toasts, Empty } from "/web/ui.js";
import { useTheme, setTheme } from "/web/theme.js";
import { ServicesTab } from "/web/services.js";
import { ChatTab } from "/web/chat.js";
import { AvatarTab } from "/web/avatar.js";
import { KanbanTab } from "/web/kanban.js";
import { ConfigTab } from "/web/config.js";
import { Palette } from "/web/palette.js";
import { Portrait, feel } from "/web/her.js";
import { stateOf, useConversation, pulse } from "/web/scene.js";

const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
const FACE = { x: 856, y: 262, h: 470 };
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
        pulse(payload.service);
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
  const [typing, setTyping] = useState(false);
  const [scene, setScene] = useState(null);
  const [sceneVisible, setSceneVisible] = useState(true);
  const [atTop, setAtTop] = useState(true);
  const filterRef = useRef(null);
  const theme = useTheme();

  useEffect(() => {
    // The disc and Aletheia go from one tab to the other: the browser draws the
    // way between the two pages. A click during a transition skips it.
    const follow = () => {
      const next = tabOfHash();
      if (!document.startViewTransition || calm.matches) { setTab(next); return; }
      document.startViewTransition(async () => {
        setTab(next);
        await new Promise((done) => { setTimeout(done, 30); });
      }).ready.catch(() => {});
    };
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

  // She leaves the scene for the header when the reader scrolls down to the list.
  useLayoutEffect(() => {
    if (!scene) { setSceneVisible(true); setAtTop(true); return undefined; }
    const page = scene.parentNode;
    const read = () => {
      setSceneVisible(page.scrollTop < scene.offsetHeight * 0.8);
      setAtTop(page.scrollTop < 24);
    };
    read();
    page.addEventListener("scroll", read, { passive: true });
    return () => page.removeEventListener("scroll", read);
  }, [scene]);

  const talk = useConversation(chat, heard);
  talk.fresh = Boolean(talk.last) && heard != null && talk.last.id > heard;
  const state = snap && stateOf(snap, { typing, thinking: talk.thinking, speaking: talk.speaking });
  useEffect(() => { if (state) feel(state.key); }, [state && state.key]);
  const away = tab === "kanban" || tab === "config" || (tab === "services" && !sceneVisible);

  const crashed = snap ? snap.services.filter((s) => s.status === "crashed").length : 0;
  useEffect(() => {
    document.title = `${crashed ? `(${crashed} en erreur) ` : ""}Aletheia, terminal`;
  }, [crashed]);

  // A dot on the Chat tab when Aletheia spoke and nobody read it. The scene shows
  // her words as a subtitle, thus it counts as a reading.
  const lastWord = lastAnswer(chat);
  const reading = tab === "chat" || (tab === "services" && sceneVisible);
  useEffect(() => { if (reading && !document.hidden) setSeen(lastWord); }, [reading, lastWord]);

  const openLogs = useCallback((name) => { go("services"); setSelected(name); }, []);
  const clearLogs = useCallback((name) => setLogs((prev) => ({ ...prev, [name]: [] })), []);

  const signal = {
    services: crashed > 0 && html`<i class="tab-dot err" title="Un service est en erreur"></i>`,
    chat: tab !== "chat" && heard != null && lastWord > Math.max(seen, heard) && html`<i class="tab-dot" title="Nouveau message"></i>`,
  };

  return html`
    <div class="shell">
      <header class=${`topbar ${tab !== "services" ? "" : atTop ? "over clear" : "over"}`}>
        <a class="brand" href="#services" aria-label="Aletheia, accueil du terminal"></a>
        <nav class="tabs" aria-label="Onglets">
          ${TABS.map(([key, label, icon]) => html`
            <a key=${key} href=${`#${key}`} aria-current=${tab === key ? "page" : undefined}>
              <${Icon} name=${icon} /><span>${label}</span>${signal[key]}</a>`)}
        </nav>
        <div class="topbar-end">
          ${state && away && html`
            <a class=${`presence ${state.key}`} href="#services" title=${state.text}
               onClick=${() => { if (scene) scene.scrollIntoView({ behavior: calm.matches ? "auto" : "smooth" }); }}>
              <span class="lens"><${Portrait} camera=${FACE} rank=${1} fps=${20} /></span>${state.verb}</a>`}
          <button type="button" class="command" onClick=${() => setPalette(true)} disabled=${!snap} aria-label="Ouvrir la palette de commandes">
            <${Icon} name="search" /><span>Commandes</span><kbd>Ctrl K</kbd></button>
          <${Segmented} label="Thème" iconOnly options=${THEMES} value=${theme} onChange=${setTheme} />
        </div>
      </header>
      ${snap && !online && html`
        <p class="offline" role="alert">Connexion au daemon perdue. L'état affiché date de la coupure, la console se reconnecte toute seule.</p>`}
      ${!snap
        ? html`<div class="body"><main class="main plain"><${Empty} title="Connexion au daemon">
            <p>Si rien ne vient, lance <code>main.py</code> dans services/terminal.</p><//></main></div>`
        : tab === "config" ? html`<${ConfigTab} />`
        : tab === "kanban" ? html`<${KanbanTab} tickets=${tickets} setTickets=${setTickets} />`
        : tab === "chat" ? html`<${ChatTab} messages=${chat} connected=${(snap.chat || {}).connected} state=${state} onTyping=${setTyping} />`
        : tab === "avatar" ? html`<${AvatarTab} avatar=${snap.avatar} s=${snap.services.find((x) => x.name === snap.avatar.service)} />`
        : html`<${ServicesTab} snap=${snap} state=${state} talk=${talk} connected=${(snap.chat || {}).connected} onTyping=${setTyping}
                                sceneRef=${setScene} sceneVisible=${sceneVisible} logs=${logs} clearLogs=${clearLogs} selected=${selected} select=${setSelected} filterRef=${filterRef} />`}
      ${palette && snap && html`<${Palette} snap=${snap} tabs=${TABS} go=${go} openLogs=${openLogs} onClose=${() => setPalette(false)} />`}
      <${Toasts} />
    </div>`;
}

render(html`<${App} />`, document.getElementById("app"));
