// The command palette (Ctrl+K): every command of the console, from the keyboard.
import { html, useState, useEffect, useLayoutEffect, useRef, useMemo } from "/web/vendor/htm-preact.module.js";
import { Icon, act, actProfile, fold, holders, isBusy, list as names, STATE_FR } from "/web/ui.js";
import { cast } from "/web/organs.js";
import { setTheme } from "/web/theme.js";

function commands(snap, tabs, go, openLogs) {
  const list = tabs.map(([key, label, icon]) => ({ icon, label, hint: "Onglet", run: () => go(key) }));
  for (const [name, members] of Object.entries(snap.profiles)) {
    const { rivals } = cast(snap, name);
    list.push(rivals.length
      ? { icon: "swap", label: `Passer au profil ${name}`, hint: `arrête ${names(rivals)}`, run: () => actProfile(name, "start", rivals) }
      : { icon: "play", label: `Démarrer le profil ${name}`, hint: `${members.length} services`, run: () => actProfile(name, "start") });
  }
  for (const s of snap.services) {
    list.push({ icon: "services", label: `Logs de ${s.name}`, hint: STATE_FR[s.status], run: () => openLogs(s.name) });
    if (isBusy(s)) continue;
    if (s.status === "running") {
      list.push({ icon: "restart", label: `Redémarrer ${s.name}`, run: () => act(s.name, "restart") });
      list.push({ icon: "stop", label: `Arrêter ${s.name}`, run: () => act(s.name, "stop") });
    } else {
      const held = holders(snap.services, s);
      list.push(held.length
        ? { icon: "swap", label: `Démarrer ${s.name}`, hint: `arrête ${names(held)}`, run: () => act(s.name, "start", held) }
        : { icon: "play", label: `Démarrer ${s.name}`, run: () => act(s.name, "start") });
    }
  }
  list.push(
    { icon: "sun", label: "Thème clair", run: () => setTheme("light") },
    { icon: "moon", label: "Thème sombre", run: () => setTheme("dark") },
    { icon: "system", label: "Thème du système", run: () => setTheme("system") },
  );
  return list;
}

export function Palette({ snap, tabs, go, openLogs, onClose }) {
  const [query, setQuery] = useState("");
  const [at, setAt] = useState(0);
  const dialog = useRef(null);
  const field = useRef(null);
  const listbox = useRef(null);
  // A layout effect: the field has the focus before the next key arrives.
  useLayoutEffect(() => { dialog.current.showModal(); field.current.focus(); }, []);

  const found = useMemo(() => {
    const words = fold(query).split(/\s+/).filter(Boolean);
    return commands(snap, tabs, go, openLogs).filter((c) => words.every((w) => fold(c.label).includes(w)));
  }, [snap, query]);
  const index = Math.min(at, Math.max(0, found.length - 1));
  useEffect(() => {
    const row = listbox.current && listbox.current.children[index];
    if (row) row.scrollIntoView({ block: "nearest" });
  }, [index]);

  const run = (command) => { if (!command) return; dialog.current.close(); command.run(); };
  const onKeyDown = (e) => {
    const step = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
    if (step && found.length) { e.preventDefault(); setAt((index + step + found.length) % found.length); }
    if (e.key === "Enter") { e.preventDefault(); run(found[index]); }
  };

  return html`
    <dialog class="palette" ref=${dialog} aria-label="Palette de commandes" onClose=${onClose}
            onClick=${(e) => { if (e.target === dialog.current) dialog.current.close(); }}>
      <div class="palette-box">
        <label class="palette-input">
          <${Icon} name="search" />
          <input ref=${field} placeholder="Onglet, service, profil, thème" value=${query} role="combobox"
                 aria-label="Commande" aria-expanded="true" aria-controls="palette-list"
                 aria-activedescendant=${found.length ? `cmd-${index}` : undefined}
                 onKeyDown=${onKeyDown} onInput=${(e) => { setQuery(e.target.value); setAt(0); }} />
          <kbd>Échap</kbd>
        </label>
        <div id="palette-list" role="listbox" class="palette-list" ref=${listbox}>
          ${found.map((c, i) => html`
            <div key=${c.label} id=${`cmd-${i}`} role="option" aria-selected=${i === index ? "true" : "false"}
                 onPointerMove=${() => { if (i !== index) setAt(i); }} onClick=${() => run(c)}>
              <${Icon} name=${c.icon} /><span>${c.label}</span>${c.hint && html`<small>${c.hint}</small>`}
            </div>`)}
          ${!found.length && html`<p>Aucune commande ne correspond.</p>`}
        </div>
      </div>
    </dialog>`;
}
