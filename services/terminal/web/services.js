// The Services tab: the state of Aletheia, the launch profiles, the host, and
// the list of the services.
import { html, useState, useEffect, useMemo } from "/web/vendor/htm-preact.module.js";
import {
  Icon, Status, Segmented, ConfirmButton, Empty, useStored,
  act, actProfile, bytes, percent, duration, plural, fold, isBusy, STATE_FR,
} from "/web/ui.js";
import { LogPanel } from "/web/logs.js";

// ---------- the state of Aletheia ----------

// One sentence says what the dots say together. `lobe_frontal` is the service
// that answers: without it, some services run but nobody is there.
function mood(services) {
  const at = (status) => services.filter((s) => s.status === status);
  const crashed = at("crashed");
  if (crashed.length) {
    return {
      kind: "err",
      title: crashed.length === 1 ? `${crashed[0].name} est tombé` : `${crashed.length} services sont tombés`,
      text: crashed.length === 1
        ? `Code de sortie ${crashed[0].exit_code ?? "inconnu"}. Ouvre ses logs pour voir la cause.`
        : crashed.map((s) => s.name).join(", "),
    };
  }
  const count = `${plural(at("running").length, "service")} sur ${services.length} en marche.`;
  const building = at("building");
  if (building.length) return { kind: "warn", title: "Compilation en cours", text: building.map((s) => s.name).join(", ") };
  if (at("starting").length) return { kind: "warn", title: "Aletheia se réveille", text: count };
  if (at("stopping").length) return { kind: "warn", title: "Aletheia s'endort", text: count };
  if (!at("running").length) return { kind: "off", title: "Aletheia dort", text: "Choisis un profil et démarre-le pour la réveiller." };
  const awake = services.some((s) => s.name === "lobe_frontal" && s.status === "running");
  return awake
    ? { kind: "ok", title: "Aletheia est réveillée", text: count }
    : { kind: "ok", title: "Aletheia dort encore", text: `${count} lobe_frontal est arrêté, donc personne ne répond.` };
}

function Presence({ services, profiles, onSelect }) {
  const names = Object.keys(profiles);
  const [kept, setProfile] = useStored("terminal.profile", names[0]);
  const profile = profiles[kept] ? kept : names[0];
  const state = mood(services);
  const members = (profiles[profile] || []).map((n) => services.find((s) => s.name === n)).filter(Boolean);
  const up = members.filter((s) => s.status === "running").length;
  const complete = up === members.length;

  return html`
    <section class=${`presence ${state.kind}`} aria-label="État d'Aletheia">
      <div class="presence-state">
        <span class="presence-mark" aria-hidden="true"></span>
        <div>
          <h1>${state.title}</h1>
          <p>${state.text}</p>
        </div>
      </div>
      ${profile && html`
        <div class="launch">
          <div class="launch-head">
            <${Segmented} label="Profil de lancement" value=${profile} onChange=${setProfile}
                          options=${names.map((n) => [n, n])} />
            <span class="launch-count">${up} / ${members.length}</span>
          </div>
          <ol class="sequence" aria-label=${`Séquence de démarrage du profil ${profile}`}>
            ${members.map((s) => html`
              <li key=${s.name}>
                <button type="button" class=${`step ${s.status}`} title=${`${s.name} : ${STATE_FR[s.status]}`}
                        aria-label=${`${s.name}, ${STATE_FR[s.status]}. Ouvrir les logs`}
                        onClick=${() => onSelect(s.name)}><span>${s.name.split(/(?<=[-_])/).map((part) => html`${part}<wbr />`)}</span></button>
              </li>`)}
          </ol>
          <div class="launch-actions">
            <button type="button" class="btn strong" disabled=${complete || members.some((s) => s.status === "starting")}
                    onClick=${() => actProfile(profile, "start")}>
              <${Icon} name="play" />${complete ? "Profil démarré" : up ? "Compléter le profil" : "Démarrer le profil"}
            </button>
            ${up > 0 && html`
              <${ConfirmButton} key=${profile} class="on-presence" confirm=${`Confirmer l'arrêt de ${plural(up, "service")}`}
                                onConfirm=${() => actProfile(profile, "stop")}>
                <${Icon} name="stop" />Arrêter le profil
              <//>`}
          </div>
        </div>`}
    </section>`;
}

// ---------- the host ----------

function Gauge({ name, ratio, value, detail }) {
  const level = ratio > 0.9 ? "crit" : ratio > 0.75 ? "hot" : "";
  return html`
    <div class="gauge">
      <dt>${name}</dt>
      <dd><b>${value}</b>${detail && html`<span>${detail}</span>`}</dd>
      ${ratio != null && html`
        <div class="track" aria-hidden="true"><i class=${level} style=${{ width: `${Math.min(100, ratio * 100)}%` }}></i></div>`}
    </div>`;
}

function Host({ host, bus }) {
  const gpu = host.gpu || {};
  const share = (used, total) => (total ? used / total : 0);
  return html`
    <dl class="host">
      <${Gauge} name="Processeur" ratio=${(host.cpu || 0) / 100} value=${percent(Math.round(host.cpu || 0))} />
      <${Gauge} name="Mémoire" ratio=${share(host.ram_used, host.ram_total)}
                value=${bytes(host.ram_used)} detail=${`sur ${bytes(host.ram_total)}`} />
      ${gpu.name && html`
        <${Gauge} name="Carte graphique" ratio=${gpu.util / 100} value=${percent(Math.round(gpu.util))}
                  detail=${`${Math.round(gpu.temp)}\u00a0°C`} />
        <${Gauge} name="VRAM" ratio=${share(gpu.vram_used, gpu.vram_total)}
                  value=${bytes(gpu.vram_used)} detail=${`sur ${bytes(gpu.vram_total)}`} />`}
      <div class="gauge">
        <dt>Bus NATS</dt>
        ${bus.up
          ? html`<dd><b>${Math.round(bus.msgs_per_min)}</b><span>msg/min, ${plural(bus.connections, "client")}</span></dd>`
          : html`<dd><b class="muted">Hors ligne</b></dd>`}
      </div>
    </dl>`;
}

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

function Actions({ s }) {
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
  const run = (action) => async (e) => {
    e.stopPropagation();
    setSent(true);
    if (!await act(s.name, action)) setSent(false);
  };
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
      : html`
        <button type="button" class=${`btn small ${s.status === "crashed" ? "primary" : ""}`} disabled=${off}
                onClick=${run("start")} aria-label=${`Démarrer ${s.name}`}>
          <${Icon} name="play" />${s.status === "crashed" ? "Relancer" : "Démarrer"}</button>`}
    </div>`;
}

const Stale = () => html`
  <span class="chip warn" title="Une source est plus récente que le binaire. Recompile le service.">périmé</span>`;

function Rows({ groups, selected, onSelect }) {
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
                <td class="c-name">
                  <div class="name-line">
                    <button type="button" class="name" aria-expanded=${selected === s.name ? "true" : "false"}
                            onClick=${(e) => { e.stopPropagation(); onSelect(s.name); }}>${s.name}</button>
                    ${s.stale && html`<${Stale} />`}
                  </div>
                  ${s.note && html`<p class="note" title=${s.note}>${s.note}</p>`}
                </td>
                <td class="c-state"><${Status} status=${s.status} /></td>
                <td class="c-spark">${up && html`<${Spark} history=${s.history} />`}</td>
                <td class="num c-cpu">${up && percent(s.cpu)}</td>
                <td class="num c-ram">${up && bytes(s.rss)}</td>
                <td class="num c-vram">${up && bytes(s.vram)}</td>
                <td class="num c-up">${up && duration(s.uptime)}</td>
                <td class="c-act"><${Actions} s=${s} /></td>
              </tr>`;
          })}
        </tbody>`)}
    </table>`;
}

function Cards({ groups, selected, onSelect }) {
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
              <footer><${Status} status=${s.status} /><${Actions} s=${s} /></footer>
            </article>`;
        })}
      </div>
    </section>`);
}

// ---------- the tab ----------

export function ServicesTab({ snap, logs, clearLogs, selected, select, filterRef }) {
  const [filter, setFilter] = useState("");
  const [scope, setScope] = useState("*");
  const [view, setView] = useStored("terminal.view", "list", (v) => v === "list" || v === "grid");
  const all = snap.services;
  const running = all.filter((s) => s.status === "running").length;
  const crashed = all.filter((s) => s.status === "crashed").length;
  const names = useMemo(() => [...new Set(all.map((s) => s.group))], [all]);

  // The filter "En erreur" disappears with the last error: do not stay on it.
  const kept = scope === "crashed" && !crashed ? "*" : scope;
  const wanted = fold(filter.trim());
  const visible = all.filter((s) => (
    (kept === "*" || (kept === "running" ? s.status === "running" : kept === "crashed" ? s.status === "crashed" : s.group === kept))
    && (!wanted || fold(`${s.name} ${s.note || ""}`).includes(wanted))
  ));
  const groups = names.map((g) => [g, visible.filter((s) => s.group === g)]).filter(([, l]) => l.length);
  const detail = selected && all.find((s) => s.name === selected);

  const chip = (key, label, count) => html`
    <button key=${key} type="button" class=${`filter ${key === "crashed" ? "err" : ""}`}
            aria-pressed=${kept === key ? "true" : "false"} onClick=${() => setScope(key)}>
      ${label}<span>${count}</span></button>`;

  return html`
    <div class="body">
      <main class="main">
        <${Presence} services=${all} profiles=${snap.profiles} onSelect=${select} />
        <${Host} host=${snap.host} bus=${snap.bus || {}} />

        <div class="bar">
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
            ? html`<${Rows} groups=${groups} selected=${selected} onSelect=${select} />`
            : html`<${Cards} groups=${groups} selected=${selected} onSelect=${select} />`}
      </main>
      ${detail && html`
        <${LogPanel} key=${detail.name} s=${detail} lines=${logs[detail.name] || []}
                     onClear=${() => clearLogs(detail.name)} onClose=${() => select(null)} />`}
    </div>`;
}
