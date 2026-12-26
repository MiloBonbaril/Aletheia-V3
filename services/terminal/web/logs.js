// The log panel of one service.
import { html, useState, useEffect, useRef, useMemo } from "/web/vendor/htm-preact.module.js";
import { Silk, organ } from "/web/organs.js";
import {
  Icon, Status, Segmented, useStored, act, copyText, clock, duration, plural, fold,
} from "/web/ui.js";

const WIDTH_DEFAULT = 460;
const WIDTH_MIN = 320;
// The room that the main column needs. The same value is in the max-width of
// .logs in style.css: change the two together. The CSS one also narrows the
// panel on its own when the window shrinks, thus no resize listener is here.
const GUTTER = 620;

function Grip({ width, onWidth }) {
  const [dragging, setDragging] = useState(false);
  const clamp = (w) => Math.min(
    Math.max(WIDTH_MIN, window.innerWidth - GUTTER), Math.max(WIDTH_MIN, Math.round(w)));
  return html`
    <div class=${`grip ${dragging ? "dragging" : ""}`} role="separator" aria-orientation="vertical"
         aria-label="Largeur du panneau de logs" aria-valuenow=${width} aria-valuemin=${WIDTH_MIN}
         tabindex="0" title="Glisser pour redimensionner, double-clic pour réinitialiser"
         onKeyDown=${(e) => {
           const step = e.key === "ArrowLeft" ? 24 : e.key === "ArrowRight" ? -24 : 0;
           if (!step) return;
           e.preventDefault();
           onWidth(clamp(width + step));
         }}
         onDblClick=${() => onWidth(clamp(WIDTH_DEFAULT))}
         onPointerDown=${(e) => {
           e.preventDefault();
           e.currentTarget.setPointerCapture(e.pointerId);
           document.body.classList.add("resizing");
           setDragging(true);
         }}
         onPointerMove=${(e) => {
           // hasPointerCapture, not the `dragging` state: a fast drag sends its
           // first moves before the re-render, and those moves were lost.
           if (e.currentTarget.hasPointerCapture(e.pointerId)) onWidth(clamp(window.innerWidth - e.clientX));
         }}
         onLostPointerCapture=${() => {
           document.body.classList.remove("resizing");
           setDragging(false);
         }}></div>`;
}

export function LogPanel({ s, lines, actions, onClear, onClose }) {
  const [follow, setFollow] = useState(true);
  const [wrap, setWrap] = useStored("terminal.logWrap", true);
  const [level, setLevel] = useState("all");
  const [query, setQuery] = useState("");
  const [width, setWidth] = useStored("terminal.logWidth", WIDTH_DEFAULT, (w) => Number.isFinite(w));
  const box = useRef(null);

  const shown = useMemo(() => {
    const wanted = fold(query.trim());
    return lines.filter((l) => (
      (level === "all" || l.level === "err" || (level === "warn" && l.level === "warn"))
      && (!wanted || fold(l.text).includes(wanted))
    ));
  }, [lines, level, query]);

  // The sequence number of the last line, not the length: the length stops at
  // the limit of the buffer, and the panel stopped following there.
  const last = shown.length ? shown[shown.length - 1].seq : 0;
  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [last, shown.length, follow, wrap]);

  const facts = [
    s.pid && `PID ${s.pid}`,
    s.uptime != null && `depuis ${duration(s.uptime)}`,
    s.exit_code != null && s.status !== "running" && `code de sortie ${s.exit_code}`,
    s.restarts > 0 && plural(s.restarts, "redémarrage"),
    s.depends_on.length > 0 && `dépend de ${s.depends_on.join(", ")}`,
  ].filter(Boolean).join(", ");

  return html`
    <aside class="panel logs" style=${{ "--panel-width": `${width}px` }} aria-label=${`Logs de ${s.name}`}>
      <${Grip} width=${width} onWidth=${setWidth} />
      <header class="panel-head">
        <div class="panel-title">
          <${Silk} name=${s.name} status=${s.status} />
          <div><h2>${s.name}</h2><p>${organ(s.name).role}</p></div>
          <button type="button" class="icon-btn" onClick=${onClose} title="Fermer (Échap)" aria-label="Fermer les logs"><${Icon} name="x" /></button>
        </div>
        <div class="panel-state"><${Status} status=${s.status} />${actions}</div>
        ${facts && html`<p class="facts">${facts}</p>`}
      </header>
      <div class="panel-tools">
        <${Segmented} label="Niveau" value=${level} onChange=${setLevel}
                      options=${[["all", "Tout"], ["warn", "Alertes"], ["err", "Erreurs"]]} />
        <label class="search">
          <${Icon} name="search" />
          <input type="search" placeholder="Chercher" aria-label="Chercher dans les logs" value=${query}
                 onInput=${(e) => setQuery(e.target.value)} />
        </label>
        <button type="button" class="icon-btn" aria-pressed=${wrap ? "true" : "false"} onClick=${() => setWrap(!wrap)}
                title="Retour à la ligne" aria-label="Retour à la ligne"><${Icon} name="wrap" /></button>
        <button type="button" class="icon-btn" disabled=${!shown.length} title="Copier les lignes affichées" aria-label="Copier les lignes affichées"
                onClick=${() => copyText(shown.map((l) => `${clock(l.t)} ${l.level} ${l.text}`).join("\n"), plural(shown.length, "ligne"))}><${Icon} name="copy" /></button>
        <button type="button" class="icon-btn" disabled=${!lines.length} title="Effacer les logs" aria-label="Effacer les logs"
                onClick=${async () => { if (await act(s.name, "clear")) onClear(); }}><${Icon} name="trash" /></button>
      </div>
      <div class="stream-wrap">
        <div class=${`stream ${wrap ? "wrap" : ""}`} ref=${box} tabindex="0" role="log" aria-live="off" aria-label="Lignes"
             onScroll=${(e) => {
               // Scroll up to read: the panel stops. Back at the bottom: it follows again.
               const t = e.currentTarget;
               const bottom = t.scrollHeight - t.scrollTop - t.clientHeight < 32;
               if (bottom !== follow) setFollow(bottom);
             }}>
          ${shown.length === 0
            ? html`<p class="stream-empty">${lines.length ? "Aucune ligne ne correspond au filtre." : "Aucune ligne pour l'instant. Les logs apparaissent dès que le service écrit."}</p>`
            : shown.map((l) => html`
                <div class=${`line ${l.level}`} key=${l.seq}>
                  <time>${clock(l.t)}</time>
                  <span class="txt">${l.level !== "info" && html`<b>${l.level === "err" ? "erreur" : "alerte"}</b> `}${l.text}</span>
                </div>`)}
        </div>
        ${!follow && shown.length > 0 && html`
          <button type="button" class="btn resume" onClick=${() => setFollow(true)}><${Icon} name="down" />Reprendre le suivi</button>`}
      </div>
    </aside>`;
}
