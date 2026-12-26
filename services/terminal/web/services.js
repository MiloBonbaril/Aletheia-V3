// The Services tab: the scene, the graphics memory, and the list of the services.
import { html, useState, useEffect, useMemo } from "/web/vendor/htm-preact.module.js";
import {
  Icon, Status, Segmented, ConfirmButton, Empty, useStored,
  act, actProfile, bytes, percent, duration, fold, holders, isBusy, list as names,
} from "/web/ui.js";
import { LogPanel } from "/web/logs.js";
import { Composer } from "/web/chat.js";
import { Silk, organ } from "/web/organs.js";
import { Scene, Dock, Subtitle, Memory, useProfile } from "/web/scene.js";

// ---------- one service ----------

// The CPU of the last two minutes. One series, thus no legend: the header of
// the column gives its name, and the title gives the peak.
function Spark({ history }) {
  const points = history.map((p) => p.cpu);
  if (points.length < 2) return null;
  const top = Math.max(...points);
  const scale = Math.max(10, top);
  const line = points.map((v, i) => (
    `${((i / (points.length - 1)) * 100).toFixed(1)},${(23 - (v / scale) * 21).toFixed(1)}`)).join(" ");
  return html`
    <svg class="spark" viewBox="0 0 100 24" preserveAspectRatio="none" role="img"
         aria-label=${`CPU sur deux minutes, pic à ${percent(top)}`}>
      <title>${`Pic à ${percent(top)} sur deux minutes`}</title>
      <polygon points=${`0,24 ${line} 100,24`} /><polyline points=${line} />
    </svg>`;
}

function Actions({ s, services }) {
  // The next sample comes up to 2 s after the click. The button says at once
  // that the command left, or the reader clicks again.
  const [sent, setSent] = useState(false);
  useEffect(() => { setSent(false); }, [s.status, s.pid]);
  useEffect(() => {
    if (!sent) return undefined;
    const timer = setTimeout(() => setSent(false), 5000);
    return () => clearTimeout(timer);
  }, [sent]);
  const off = sent || isBusy(s);
  const send = async (action, replace) => {
    setSent(true);
    if (!await act(s.name, action, replace)) setSent(false);
  };
  const run = (action) => (e) => { e.stopPropagation(); send(action); };
  const held = s.status === "running" ? [] : holders(services, s);
  return html`
    <div class="actions">
      ${s.can_rebuild && html`
        <button type="button" class="icon-btn" disabled=${off} onClick=${run("rebuild")}
                title="Recompiler" aria-label=${`Recompiler ${s.name}`}><${Icon} name="build" /></button>`}
      ${s.status === "running" ? html`
        <button type="button" class="icon-btn" disabled=${off} onClick=${run("restart")}
                title="Redémarrer" aria-label=${`Redémarrer ${s.name}`}><${Icon} name="restart" /></button>
        <button type="button" class="btn small" disabled=${off} onClick=${run("stop")}
                aria-label=${`Arrêter ${s.name}`}><${Icon} name="stop" />Arrêter</button>`
      : held.length ? html`
        <${ConfirmButton} class="small" disabled=${off} confirm=${`Arrêter ${names(held)} ?`}
                          onConfirm=${() => send("start", held)}><${Icon} name="swap" />Échanger<//>`
      : html`
        <button type="button" class=${`btn small ${s.status === "crashed" ? "primary" : ""}`} disabled=${off}
                onClick=${run("start")} aria-label=${`Démarrer ${s.name}`}>
          <${Icon} name="play" />${s.status === "crashed" ? "Relancer" : "Démarrer"}</button>`}
    </div>`;
}

const Stale = () => html`
  <span class="chip warn" title="Une source est plus récente que le binaire. Recompile le service.">périmé</span>`;

function Rows({ groups, services, selected, onSelect }) {
  return html`
    <table class="services">
      <thead><tr>
        <th scope="col">Service</th><th scope="col" class="c-state">État</th>
        <th scope="col" class="c-spark">CPU, 2 min</th>
        <th scope="col" class="num c-cpu">CPU</th><th scope="col" class="num c-ram">RAM</th>
        <th scope="col" class="num c-vram">VRAM</th><th scope="col" class="num c-up">Durée</th>
        <th scope="col"><span class="sr-only">Actions</span></th>
      </tr></thead>
      ${groups.map(([group, list]) => html`
        <tbody key=${group}>
          <tr class="group"><th scope="rowgroup" colspan="8">${group}</th></tr>
          ${list.map((s) => {
            const up = s.status === "running";
            return html`
              <tr key=${s.name} class=${`row ${s.status} ${selected === s.name ? "selected" : ""}`}
                  onClick=${() => onSelect(s.name)}>
                <td class="c-name"><div class="c-name-in">
                  <${Silk} name=${s.name} status=${s.status} />
                  <div class="c-name-text"><div class="name-line">
                    <button type="button" class="name" aria-expanded=${selected === s.name ? "true" : "false"}
                            onClick=${(e) => { e.stopPropagation(); onSelect(s.name); }}>${s.name}</button>
                    ${s.stale && html`<${Stale} />`}
                  </div>
                  <p class="note" title=${s.note}>${s.note || organ(s.name).role}</p></div></div>
                </td>
                <td class="c-state"><${Status} status=${s.status} /></td>
                <td class="c-spark">${up && html`<${Spark} history=${s.history} />`}</td>
                <td class="num c-cpu">${up && percent(s.cpu)}</td>
                <td class="num c-ram">${up && bytes(s.rss)}</td>
                <td class="num c-vram">${up && bytes(s.vram)}</td>
                <td class="num c-up">${up && duration(s.uptime)}</td>
                <td class="c-act"><${Actions} s=${s} services=${services} /></td>
              </tr>`;
          })}
        </tbody>`)}
    </table>`;
}

function Cards({ groups, services, selected, onSelect }) {
  return groups.map(([group, list]) => html`
    <section key=${group} class="card-group">
      <h2>${group}</h2>
      <div class="cards">
        ${list.map((s) => {
          const up = s.status === "running";
          return html`
            <article key=${s.name} class=${`card ${s.status} ${selected === s.name ? "selected" : ""}`}
                     onClick=${() => onSelect(s.name)}>
              <div class="name-line">
                <${Silk} name=${s.name} status=${s.status} />
                <button type="button" class="name" aria-expanded=${selected === s.name ? "true" : "false"}
                        onClick=${(e) => { e.stopPropagation(); onSelect(s.name); }}>${s.name}</button>
                ${s.stale && html`<${Stale} />`}
              </div>
              ${s.note && html`<p class="note" title=${s.note}>${s.note}</p>`}
              ${up && html`
                <${Spark} history=${s.history} />
                <dl class="card-stats">
                  <div><dt>CPU</dt><dd>${percent(s.cpu)}</dd></div>
                  <div><dt>RAM</dt><dd>${bytes(s.rss)}</dd></div>
                  <div><dt>VRAM</dt><dd>${bytes(s.vram)}</dd></div>
                  <div><dt>Durée</dt><dd>${duration(s.uptime)}</dd></div>
                </dl>`}
              <footer><${Status} status=${s.status} /><${Actions} s=${s} services=${services} /></footer>
            </article>`;
        })}
      </div>
    </section>`);
}

// ---------- the tab ----------

export function ServicesTab({ snap, state, talk, connected, onTyping, logs, clearLogs, selected, select, filterRef, sceneRef, sceneVisible }) {
  const [filter, setFilter] = useState("");
  const [scope, setScope] = useState("*");
  const [view, setView] = useStored("terminal.view", "list", (v) => v === "list" || v === "grid");
  const [profile, setProfile] = useProfile(snap.profiles);
  const all = snap.services;
  const running = all.filter((s) => s.status === "running").length;
  const crashed = all.filter((s) => s.status === "crashed").length;
  const names = useMemo(() => [...new Set(all.map((s) => s.group))], [all]);

  // The filter "En erreur" disappears with the last error: do not stay on it.
  const kept = scope === "crashed" && !crashed ? "*" : scope;
  const wanted = fold(filter.trim());
  const visible = all.filter((s) => (
    (kept === "*" || (kept === "running" ? s.status === "running" : kept === "crashed" ? s.status === "crashed" : s.group === kept))
    && (!wanted || fold(`${s.name} ${organ(s.name).role} ${s.note || ""}`).includes(wanted))
  ));
  const groups = names.map((g) => [g, visible.filter((s) => s.group === g)]).filter(([, l]) => l.length);
  const detail = selected && all.find((s) => s.name === selected);

  const chip = (key, label, count) => html`
    <button key=${key} type="button" class=${`filter ${key === "crashed" ? "err" : ""}`}
            aria-pressed=${kept === key ? "true" : "false"} onClick=${() => setScope(key)}>
      ${label}<span>${count}</span></button>`;

  return html`
    <div class="body">
      <main class="main home">
        <${Scene} snap=${snap} state=${state} profile=${profile} selected=${selected} onSelect=${select}
                  sceneRef=${sceneRef} visible=${sceneVisible}>
          <${Subtitle} last=${talk.last} fresh=${talk.fresh && ["awake", "listening", "thinking", "speaking"].includes(state.key)} />
          <${Dock} snap=${snap} state=${state} profile=${profile} setProfile=${setProfile} onSelect=${select}
                   composer=${html`<${Composer} connected=${connected} onTyping=${onTyping} />`} />
        <//>
        <div class="ribbon" aria-hidden="true"></div>
        <${Memory} snap=${snap} onSelect=${select} />

        <section class="stable" aria-label="Tous les services">
          <div class="bar">
            <h2>Services</h2>
            <div class="filters" role="group" aria-label="Filtrer par groupe">
              ${chip("*", "Tous", all.length)}
              ${chip("running", "Actifs", running)}
              ${crashed > 0 && chip("crashed", "En erreur", crashed)}
              ${names.map((g) => chip(g, g, all.filter((s) => s.group === g).length))}
            </div>
            <div class="bar-end">
              <label class="search">
                <${Icon} name="search" />
                <input ref=${filterRef} type="search" placeholder="Filtrer" aria-label="Filtrer les services"
                       value=${filter} onInput=${(e) => setFilter(e.target.value)}
                       onKeyDown=${(e) => { if (e.key === "Escape") { setFilter(""); e.currentTarget.blur(); } }} />
                <kbd>/</kbd>
              </label>
              <${Segmented} label="Affichage" iconOnly value=${view} onChange=${setView}
                            options=${[["list", "Liste", "list"], ["grid", "Grille", "grid"]]} />
              <${ConfirmButton} disabled=${!all.some((s) => s.status === "running" || isBusy(s))}
                                confirm="Confirmer l'arrêt total" onConfirm=${() => actProfile("all", "stop")}>
                Tout arrêter
              <//>
            </div>
          </div>

          ${groups.length === 0
            ? html`
              <${Empty} title="Aucun service ne correspond">
                <button type="button" class="btn" onClick=${() => { setFilter(""); setScope("*"); }}>Effacer les filtres</button>
              <//>`
            : view === "list"
              ? html`<${Rows} groups=${groups} services=${snap.services} selected=${selected} onSelect=${select} />`
              : html`<${Cards} groups=${groups} services=${snap.services} selected=${selected} onSelect=${select} />`}
        </section>
      </main>
      ${detail && html`
        <${LogPanel} key=${detail.name} s=${detail} lines=${logs[detail.name] || []} actions=${html`<${Actions} s=${detail} />`}
                     onClear=${() => clearLogs(detail.name)} onClose=${() => select(null)} />`}
    </div>`;
}
