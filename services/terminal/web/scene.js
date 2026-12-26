// The scene: Aletheia in the middle, and around her the services that make her.
// Each one is a silk on the ring of the disc, with a nerve that goes to the
// organ it runs. The ring is also the start sequence, clockwise.
import {
  html, useState, useEffect, useLayoutEffect, useMemo, useRef,
} from "/web/vendor/htm-preact.module.js";
import {
  Icon, ConfirmButton, act, actProfile, bytes, percent, plural, isBusy, list, STATE_FR, useStored,
} from "/web/ui.js";
import { Portrait, gesture, say, useSpeaking } from "/web/her.js";
import { Silk, cast, organ } from "/web/organs.js";

// ---------- the state of Aletheia ----------

// `lobe_frontal` is the service that answers: without it, some services run but
// nobody is there. One verb says it all, and one sentence gives the detail.
export function stateOf(snap, { typing, thinking, speaking } = {}) {
  const all = snap.services;
  const at = (status) => all.filter((s) => s.status === status);
  const running = at("running");
  const crashed = at("crashed");
  const moving = [...at("building"), ...at("starting")];
  const mind = all.some((s) => s.name === "lobe_frontal" && s.status === "running");
  const count = `${plural(running.length, "service")} sur ${all.length} en marche.`;

  if (crashed.length) {
    const [first] = crashed;
    return {
      key: "unwell", verb: "vacille", crashed: first,
      text: crashed.length === 1
        ? `${first.name} est tombé avec le code ${first.exit_code ?? "inconnu"}.`
        : `${plural(crashed.length, "service")} sont tombés : ${crashed.map((s) => s.name).join(", ")}.`,
    };
  }
  if (speaking && mind) return { key: "speaking", verb: "parle", text: count };
  if (moving.length) {
    const building = moving[0].status === "building";
    return {
      key: mind ? "awake" : "waking", verb: building ? "se prépare" : mind ? "veille" : "s'éveille",
      text: building ? `Compilation de ${moving[0].name}.` : `${moving[0].name} démarre.`,
    };
  }
  if (at("stopping").length) return { key: "dozing", verb: "s'endort", text: `${at("stopping")[0].name} s'arrête.` };
  if (!running.length) return { key: "asleep", verb: "dort", text: "Tous ses services sont arrêtés." };
  if (!mind) return { key: "dozing", verb: "somnole", text: `${count} lobe_frontal est arrêté, donc personne ne répond.` };
  if (thinking) return { key: "thinking", verb: "réfléchit", text: count };
  if (typing) return { key: "listening", verb: "écoute", text: count };
  return { key: "awake", verb: "veille", text: count };
}

/** What the conversation says about her: she thinks, she speaks. */
export function useConversation(messages, heard) {
  const mouth = useSpeaking();
  const lastOne = messages[messages.length - 1];
  const said = useRef({ id: 0, length: 0 });
  // Only the text that arrives now goes to her mouth, not the kept messages.
  useEffect(() => {
    if (heard == null || !lastOne || lastOne.role !== "aletheia" || lastOne.id <= heard) return;
    const from = said.current.id === lastOne.id ? said.current.length : 0;
    if (lastOne.text.length > from) say(lastOne.text.slice(from));
    said.current = { id: lastOne.id, length: lastOne.text.length };
  }, [lastOne && lastOne.id, lastOne && lastOne.text, heard]);

  const waiting = lastOne && lastOne.role === "moi" && Date.now() / 1000 - lastOne.t < 45;
  const [, wake] = useState(0);
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = setTimeout(() => wake((n) => n + 1), 45500);
    return () => clearTimeout(timer);
  }, [waiting, lastOne && lastOne.id]);
  return {
    thinking: Boolean(waiting),
    speaking: mouth || Boolean(lastOne && lastOne.role === "aletheia" && !lastOne.done && lastOne.text),
    last: lastOne,
  };
}

// ---------- activity: one log line is one pulse on the nerve ----------

const listeners = new Set();
const lastPulse = new Map();
export function pulse(name) {
  const now = performance.now();
  if (now - (lastPulse.get(name) || 0) < 420) return;
  lastPulse.set(name, now);
  listeners.forEach((f) => f(name));
}

// ---------- geometry ----------

// The top of the frame, in units of the model. Her ears are at 8 at rest, and
// they go up when she pays attention.
const TOP = -58;
const calm = window.matchMedia("(prefers-reduced-motion: reduce)");

/** W and page: the size of the scrolling page, not of the scene. The scene takes
    its height from them: if it measured itself, it could never become wide again. */
function compose(W, page, members, focus) {
  // The wide scene needs a landscape frame: lower than that, her sleeves go over
  // the headline.
  const wide = W >= 1120 && page >= 560 && W >= page * 1.3;
  const H = Math.round(wide ? Math.max(580, page - 58) : Math.max(390, Math.min(560, page * 0.64)));
  const top = wide ? 74 : 64;
  const r = wide
    ? Math.max(190, Math.min(560, (H - top) * 0.395, W * 0.212))
    : Math.max(118, Math.min(250, (H - top) * 0.4, W * 0.36));
  // The labels need their place outside the ring: all of it, the name and the
  // role only, or nothing.
  const margin = W / 2 - r - 62;
  const labels = margin >= 184 ? "full" : margin >= 134 ? "short" : "";
  const cx = W / 2;
  const cy = top + r * 1.17;
  const scale = r / 318;                       // pixels for one unit of the model
  const her = { top: cy - r * 1.17 + (TOP - 2) * scale, width: Math.min(W, r * 3.1) };
  her.height = Math.max(120, H - her.top);
  const camera = { x: 856, y: TOP + her.height / scale / 2, h: her.height / scale };
  const place = ([x, y]) => [cx + (x - 856) * scale, her.top + (y - TOP) * scale];

  // The ring, clockwise from the bottom left. The two sides have the same
  // height for the same rank, thus the eye reads two columns.
  const left = Math.ceil(members.length / 2);
  const rows = Math.max(left, members.length - left);
  const from = wide ? 0.24 : 0.62;             // the lowest one, in radius from the centre
  const k = wide ? Math.max(1, Math.min(1.5, r / 340)) : 1;   // the silks grow with a large screen
  const step = Math.min((from + 0.83) * r / Math.max(1, rows - 1), wide ? 78 * k : 64);
  const reach = r + (labels ? 38 * k : 20);
  const nodes = members.map((s, i) => {
    const side = i < left ? -1 : 1;
    const rank = i < left ? i : members.length - 1 - i;       // 0 is the lowest one
    const y = from * r - rank * step;
    const x = side * Math.sqrt(Math.max(0, reach * reach - y * y));
    const from2 = [cx + x, cy + y];
    const to = place(organ(s.name).at);
    const bend = [from2[0] + (to[0] - from2[0]) * 0.45, from2[1]];
    const path = `M${from2.map(Math.round)}C${bend.map(Math.round)} ${Math.round(to[0] + side * r * 0.32)},${Math.round(to[1])} ${to.map(Math.round)}`;
    return { s, side, x: from2[0], y: from2[1], to, path };
  });

  const picked = focus && nodes.find((n) => n.s.name === focus);
  if (picked) {
    const [ax] = organ(focus).at;
    camera.h /= 1.14;
    camera.x += (ax - 856) * 0.2;
    camera.y = camera.h / 2 + TOP;       // her ears stay in the frame
  }

  // The headline takes the height that stays between the lowest label and the
  // dock, and the subtitle takes the width that stays between its two words.
  const foot = Math.max(148, Math.min(186, H * 0.22));
  const lowest = cy + from * r + 34 * k;
  const head = Math.max(44, Math.min(W * 0.082, (H - foot - lowest) / 0.8));
  const middle = W - 2 * (Math.max(16, Math.min(48, W * 0.032)) + 3.42 * head) - 20;
  return { W, H, wide, labels, r, cx, cy, her, camera, nodes, picked, k, foot, head, middle };
}

function useSize(ref) {
  const [size, setSize] = useState(null);
  useLayoutEffect(() => {
    const page = ref.current.closest(".main");
    const read = () => setSize({ W: page.clientWidth, H: page.clientHeight });
    read();
    const observer = new ResizeObserver(read);
    observer.observe(page);
    return () => observer.disconnect();
  }, []);
  return size;
}

/** The dial inside the disc: one arc for each service, in the start order. */
function Dial({ nodes, r }) {
  const n = nodes.length;
  if (!n) return null;
  const radius = r - Math.max(9, r * 0.045);
  const start = 128;
  const span = 284;
  const gap = 1.6;
  const point = (deg) => [r + radius * Math.cos((deg * Math.PI) / 180), r + radius * Math.sin((deg * Math.PI) / 180)].map((v) => v.toFixed(1));
  return html`
    <svg class="dial" viewBox=${`0 0 ${2 * r} ${2 * r}`} aria-hidden="true">
      ${[0.8, 0.6, 0.4].map((k) => html`<circle class="lane" cx=${r} cy=${r} r=${r * k} />`)}
      ${nodes.map(({ s }, i) => {
        const a = start + (span / n) * i + gap;
        const b = start + (span / n) * (i + 1) - gap;
        return html`<path key=${s.name} class=${`arc ${s.status}`} style=${{ strokeWidth: Math.max(5, r * 0.026) }}
                          d=${`M${point(a)}A${radius} ${radius} 0 0 1 ${point(b)}`} />`;
      })}
    </svg>`;
}

const metricOf = (s, bus) => {
  if (s.status !== "running") return s.status === "stopped" ? "" : STATE_FR[s.status].toLowerCase();
  if (s.name === "nats" && bus.up) return `${Math.round(bus.msgs_per_min)} msg/min`;
  if (s.vram > 5e7) return `${bytes(s.vram)} de VRAM`;
  return s.cpu >= 0.05 ? `${percent(s.cpu)} de CPU` : "";
};

// ---------- the scene ----------

let opened = false;

export function Scene({ snap, state, profile, selected, onSelect, sceneRef, visible, children }) {
  const [opening] = useState(!opened);
  useEffect(() => { opened = true; }, []);
  const area = useRef(null);
  const sparks = useRef(null);
  const size = useSize(area);
  const [hovered, setHovered] = useState(null);
  const members = useMemo(() => {
    // The profile first, in its order. Then whatever runs outside it: the scene
    // never hides a service that is alive or that has fallen.
    const { members: wanted } = cast(snap, profile);
    return [...wanted, ...snap.services.filter((s) => !wanted.includes(s) && s.status !== "stopped")];
  }, [snap, profile]);
  const g = size && compose(size.W, size.H, members, selected);
  const paths = useRef({});
  paths.current = g ? Object.fromEntries(g.nodes.map((n) => [n.s.name, n.path])) : {};

  // A pulse is a real log line of the service, not a decoration.
  useEffect(() => {
    if (calm.matches || !visible) return undefined;
    const show = (name) => {
      const path = paths.current[name];
      if (!path || !sparks.current || document.hidden || sparks.current.childElementCount > 24) return;
      const dot = document.createElement("i");
      dot.style.offsetPath = `path("${path}")`;
      sparks.current.append(dot);
      const way = organ(name).out ? ["100%", "0%"] : ["0%", "100%"];
      dot.animate(
        [{ offsetDistance: way[0], opacity: 0 }, { opacity: 1, offset: 0.15 }, { opacity: 1, offset: 0.8 }, { offsetDistance: way[1], opacity: 0 }],
        { duration: 1100, easing: "cubic-bezier(.45,.05,.4,1)" },
      ).finished.then(() => dot.remove(), () => dot.remove());
    };
    listeners.add(show);
    return () => listeners.delete(show);
  }, [visible]);

  // The bus is the nervous system: its nerve beats at the rhythm of the messages.
  const rate = snap.bus && snap.bus.up ? snap.bus.msgs_per_min : 0;
  const beat = rate ? Math.round(Math.max(520, Math.min(6000, 60000 / rate))) : 0;
  useEffect(() => {
    if (!beat) return undefined;
    const timer = setInterval(() => pulse("nats"), beat);
    return () => clearInterval(timer);
  }, [beat]);

  const react = (name) => {
    setHovered(name);
    if (name === "io_oreilles" || name === "io_oreilles_discord") gesture("earFlick");
    if (name === "cortex" || name === "lobe_frontal") gesture("nod", 0.4);
  };
  const move = (e) => {
    if (e.pointerType === "touch") return;
    const box = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--px", (((e.clientX - box.left) / box.width) * 2 - 1).toFixed(3));
    e.currentTarget.style.setProperty("--py", (((e.clientY - box.top) / box.height) * 2 - 1).toFixed(3));
  };

  const lit = hovered || selected;
  const vars = g ? {
    "--scene": `${g.H}px`, "--k": g.k, "--cx": `${g.cx}px`, "--cy": `${g.cy}px`, "--r": `${g.r}px`,
    "--her-top": `${g.her.top}px`, "--her-width": `${g.her.width}px`,
    "--foot": `${g.foot}px`, "--headline": `${g.head}px`, "--middle": `${g.middle}px`,
  } : {};
  const touch = lit && g && g.nodes.find((n) => n.s.name === lit);

  return html`
    <section class=${`scene ${state.key} ${g && g.wide ? "wide" : "narrow"} ${selected ? "focused" : ""} ${opening ? "opening" : ""}`} ref=${sceneRef}
             style=${vars} aria-label="Aletheia" onPointerMove=${move}>
      <div class="ring-area" ref=${area}>
        ${g && html`
          <div class="disc"><${Dial} nodes=${g.nodes} r=${g.r} /></div>
          <svg class="nerves" aria-hidden="true">
            ${g.nodes.map((n) => html`<path key=${n.s.name} d=${n.path} class=${`${n.s.status} ${lit === n.s.name ? "lit" : ""}`} />`)}
          </svg>
          <div class="sparks" ref=${sparks} aria-hidden="true"></div>
          <${Title} verb=${state.verb} />
          <${Portrait} camera=${g.camera} visible=${visible} rank=${3} touch />
          ${touch && !g.picked && html`<span class="organ-mark" style=${{ left: `${touch.to[0]}px`, top: `${touch.to[1]}px` }}></span>`}
          <ol class=${`nodes ${g.labels ? "" : "bare"}`} aria-label="Services, dans l'ordre de démarrage">
            ${g.nodes.map((n, i) => {
              const metric = metricOf(n.s, snap.bus || {});
              return html`
                <li key=${n.s.name} class=${`node ${n.side < 0 ? "left" : "right"} ${n.s.status}`}
                    style=${{ left: `${n.x}px`, top: `${n.y}px`, "--i": i }}>
                  <button type="button" aria-expanded=${selected === n.s.name ? "true" : "false"}
                          aria-label=${`${n.s.name}, ${organ(n.s.name).role}, ${STATE_FR[n.s.status]}. Ouvrir`}
                          title=${g.labels ? undefined : n.s.name}
                          onPointerEnter=${() => react(n.s.name)} onPointerLeave=${() => setHovered(null)}
                          onFocus=${() => setHovered(n.s.name)} onBlur=${() => setHovered(null)}
                          onClick=${() => onSelect(selected === n.s.name ? null : n.s.name)}>
                    <${Silk} name=${n.s.name} status=${n.s.status} />
                    ${g.labels && html`<span class="node-text"><b>${n.s.name}</b><small>${organ(n.s.name).role}${metric && g.labels === "full" && html`<em>${metric}</em>`}</small></span>`}
                  </button>
                </li>`;
            })}
          </ol>`}
      </div>
      ${children}
    </section>`;
}

// The two words stand on each side of her. The part of a letter that goes on
// the disc changes its ink: a second copy, cut by the same circle.
function Title({ verb }) {
  const words = html`<span class="word">Aletheia</span> <span class="word verb" key=${verb}><i>${verb}</i></span>`;
  return html`
    <h1 class="headline">${words}</h1>
    <div class="headline on-disc" aria-hidden="true">${words}</div>`;
}

// ---------- under her: one action, and the facts ----------

const count = (members) => members.filter((s) => s.status === "running").length;

export function Dock({ snap, state, profile, setProfile, composer, onSelect }) {
  const names = Object.keys(snap.profiles);
  const { members, standIns, rivals } = cast(snap, profile);
  const up = count(members);
  // Two services that take the same device never run together: a change of
  // profile says which ones it stops, and waits for a second click.
  const change = (base, cls, label) => (rivals.length
    ? html`<${ConfirmButton} key=${`${profile} change`} base=${base} class=${cls} confirm=${`Arrêter ${list(rivals)} ?`}
             onConfirm=${() => actProfile(profile, "start", rivals)}><${Icon} name="swap" />Passer à ${profile}<//>`
    : html`<button type="button" class=${`${base} ${cls}`} onClick=${() => actProfile(profile, "start")}>${label}</button>`);
  const sleep = () => { actProfile(profile, "stop"); standIns.forEach((name) => act(name, "stop")); };
  const moving = members.some((s) => isBusy(s));
  const mind = snap.services.some((s) => s.name === "lobe_frontal" && s.status === "running");
  const { host, bus } = snap;
  const gpu = host.gpu || {};

  // One action in the middle, the one that this state calls for.
  let action;
  if (state.crashed) {
    action = html`
      <div class="cta-row">
        <button type="button" class="cta alarm" onClick=${() => act(state.crashed.name, "start")}><${Icon} name="restart" />Relancer ${state.crashed.name}</button>
        <button type="button" class="cta ghost" onClick=${() => onSelect(state.crashed.name)}>Ses logs</button>
      </div>`;
  } else if (mind) action = composer;
  else if (moving) {
    action = html`
      <div class="progress" role="status">
        <b>${up}<span> sur ${members.length}</span></b>
        <span class="progress-track"><i style=${{ transform: `scaleX(${up / Math.max(1, members.length)})` }}></i></span>
      </div>`;
  } else {
    action = rivals.length ? change("cta", "") : html`
      <button type="button" class="cta" onClick=${() => actProfile(profile, "start")} disabled=${up === members.length}>
        <${Icon} name="play" />${up === members.length ? "Profil démarré" : up ? "Démarrer le reste" : "Réveiller Aletheia"}</button>`;
  }

  return html`
    <div class="dock">
      <div class="dock-state">
        <p>${state.text}</p>
        <div class="dock-tools">
          <label class="profile"><span>Profil</span>
            <select value=${profile} onChange=${(e) => setProfile(e.target.value)}>
              ${names.map((n) => html`<option key=${n} value=${n}>${n}</option>`)}
            </select></label>
          <span class="dock-count">${up} sur ${members.length}</span>
          ${mind && up < members.length && !moving && !state.crashed && change("btn", "small", "Compléter")}
          ${up > 0 && html`
            <${ConfirmButton} key=${profile} class="small" confirm=${`Arrêter ${plural(up, "service")} ?`} onConfirm=${sleep}>Endormir<//>`}
        </div>
      </div>
      <div class="dock-action">${action}</div>
      <dl class="dock-host">
        ${gpu.name && html`<div><dt>GPU, ${Math.round(gpu.temp)} °C</dt><dd>${percent(Math.round(gpu.util))}</dd></div>`}
        <div><dt>CPU</dt><dd>${percent(Math.round(host.cpu || 0))}</dd></div>
        <div><dt>RAM</dt><dd>${bytes(host.ram_used)}</dd></div>
        <div><dt>${bus && bus.up ? "Messages/min" : "Bus"}</dt><dd>${bus && bus.up ? Math.round(bus.msgs_per_min).toLocaleString("fr-FR") : html`<span class="off">coupé</span>`}</dd></div>
      </dl>
    </div>`;
}

/** What she said last, as a subtitle. It stays the time to read it. */
export function Subtitle({ last, fresh }) {
  const [shown, setShown] = useState(null);
  const text = last && last.role === "aletheia" && fresh ? last.text : "";
  useEffect(() => {
    if (!text) { setShown(null); return undefined; }
    setShown(text);
    if (!last.done) return undefined;
    const timer = setTimeout(() => setShown(null), 5000 + text.length * 60);
    return () => clearTimeout(timer);
  }, [text, last && last.done]);
  if (!shown) return null;
  // Only the end of a long answer: the rest is in the Chat tab.
  const cut = shown.length > 170 ? `…${shown.slice(shown.indexOf(" ", shown.length - 160))}` : shown;
  return html`<p class="subtitle" role="status"><span>${cut}</span></p>`;
}

// ---------- the graphics memory ----------

export function Memory({ snap, onSelect }) {
  const gpu = snap.host.gpu || {};
  if (!gpu.name) return null;
  const users = snap.services.filter((s) => s.vram > 0).sort((a, b) => b.vram - a.vram);
  const known = users.reduce((n, s) => n + s.vram, 0);
  const other = Math.max(0, gpu.vram_used - known);
  const free = Math.max(0, gpu.vram_total - gpu.vram_used);
  const share = (n) => `${Math.max(0.4, (n / gpu.vram_total) * 100)}%`;
  const tight = free < gpu.vram_total * 0.08;
  return html`
    <section class="memory" aria-label="Mémoire de la carte graphique">
      <header>
        <h2>${bytes(free)} de VRAM ${tight ? "seulement" : "libres"}</h2>
        <p>${gpu.name.replace("NVIDIA GeForce ", "")}, ${bytes(gpu.vram_used)} occupés sur ${bytes(gpu.vram_total)}</p>
      </header>
      <div class=${`memory-bar ${tight ? "tight" : ""}`} aria-hidden="true">
        ${users.map((s) => html`<span key=${s.name} class="used" style=${{ width: share(s.vram) }} title=${`${s.name} : ${bytes(s.vram)}`}><${Silk} name=${s.name} /></span>`)}
        ${other > 0 && html`<span class="other" style=${{ width: share(other) }} title=${`Hors d'Aletheia : ${bytes(other)}`}></span>`}
      </div>
      <ul class="memory-list">
        ${users.map((s) => html`
          <li key=${s.name}><button type="button" onClick=${() => onSelect(s.name)}><${Silk} name=${s.name} /><b>${s.name}</b><span>${bytes(s.vram)}</span></button></li>`)}
        ${other > 0 && html`<li class="rest"><i class="swatch"></i><b>Hors d'Aletheia</b><span>${bytes(other)}</span></li>`}
      </ul>
    </section>`;
}

export const useProfile = (profiles) => {
  const names = Object.keys(profiles);
  const [kept, set] = useStored("terminal.profile", names[0]);
  return [profiles[kept] ? kept : names[0], set];
};
