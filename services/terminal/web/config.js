// The Config tab: the text files that services.toml declares.
import { html, useState, useEffect, useCallback } from "/web/vendor/htm-preact.module.js";
import { Icon, ConfirmButton, Empty, markUnsaved, act, toast, plural } from "/web/ui.js";
import { switches, flip } from "/web/soundboard.js";

// One entry for each open file: { text, mtime, draft, note }. It lives outside
// the component, thus a change of file or of tab never loses a draft.
const docs = {};
let current = null;
const dirtyDoc = (doc) => Boolean(doc) && doc.draft !== doc.text;

export function ConfigTab() {
  const [files, setFiles] = useState(null);
  const [name, setName] = useState(current);
  const [failure, setFailure] = useState(null);
  const [, redraw] = useState(0);
  const doc = docs[name];
  const dirty = dirtyDoc(doc);
  const file = (files || []).find((f) => f.name === name);

  const patch = useCallback((n, change) => {
    docs[n] = { ...docs[n], ...change };
    markUnsaved(`config:${n}`, dirtyDoc(docs[n]));
    redraw((x) => x + 1);
  }, []);

  const load = useCallback(async (n) => {
    try {
      const response = await fetch(`/api/config/${encodeURIComponent(n)}`);
      if (!response.ok) throw new Error();
      const d = await response.json();
      patch(n, { text: d.text, draft: d.text, mtime: d.mtime, note: null });
    } catch {
      toast(`Lecture de ${n} impossible`, "err");
    }
  }, [patch]);

  const open = useCallback((n) => {
    current = n;
    setName(n);
    // A file with no draft is read again: an editor or git can have changed it.
    if (!dirtyDoc(docs[n])) load(n);
  }, [load]);

  useEffect(() => {
    fetch("/api/config")
      .then((r) => r.json())
      .then((d) => {
        setFiles(d.files);
        const first = d.files.find((f) => f.name === current) || d.files[0];
        if (first) open(first.name);
      })
      .catch(() => setFailure("Le daemon ne répond pas. Vérifie que main.py tourne."));
  }, [open]);

  // The same file also lives in an editor and in git. `mtime` is the version the
  // browser read; the daemon refuses to write over a version it never saw.
  const save = async (mtime, text = doc.draft) => {
    let response;
    try {
      response = await fetch(`/api/config/${encodeURIComponent(name)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, mtime: mtime ?? doc.mtime }),
      });
    } catch {
      patch(name, { note: { kind: "err", text: "Le daemon ne répond pas. Rien n'est enregistré." } });
      return;
    }
    const body = await response.json().catch(() => ({}));
    if (response.status === 409) {
      patch(name, { note: { kind: "warn", text: "Le fichier a changé sur le disque depuis l'ouverture.", conflict: body } });
    } else if (!response.ok) {
      patch(name, { note: { kind: "err", text: "Le daemon a refusé l'écriture." } });
    } else {
      patch(name, {
        text,
        mtime: body.mtime,
        note: {
          kind: "ok",
          text: body.applied ? "Enregistré, appliqué au prochain prompt." : "Enregistré.",
          service: body.service,  // absent quand le service suit le fichier tout seul
        },
      });
    }
  };

  // One click is enough when the file has no other change. With a draft in
  // progress, the switch goes in the draft: a click never saves half an edit.
  const turn = (item) => {
    const text = flip(doc.draft, item);
    patch(name, { draft: text, note: null });
    if (!dirty) save(doc.mtime, text);
  };

  if (failure) return html`<div class="body"><main class="main"><${Empty} title=${failure} /></main></div>`;
  if (files && !files.length) {
    return html`<div class="body"><main class="main"><${Empty} title="Aucun fichier à éditer">
      <p>Ajoute un bloc <code>[[config_file]]</code> à services.toml.</p><//></main></div>`;
  }
  const note = doc && doc.note;

  return html`
    <div class="body">
      <main class="main config">
        <header class="page-head">
          <div class="page-title"><h1>Config</h1></div>
          <nav class="files" aria-label="Fichiers">
            ${(files || []).map((f) => html`
              <button key=${f.name} type="button" class="filter" aria-pressed=${name === f.name ? "true" : "false"}
                      onClick=${() => open(f.name)}>
                ${f.name}${dirtyDoc(docs[f.name]) && html`<i class="unsaved" title="Modifications non enregistrées"></i>`}
              </button>`)}
          </nav>
          <div class="page-actions">
            ${dirty && html`
              <${ConfirmButton} key=${name} confirm="Abandonner mes modifications" onConfirm=${() => load(name)}>Annuler<//>`}
            <button type="button" class="btn primary" onClick=${() => save()} disabled=${!dirty}>Enregistrer <kbd>Ctrl S</kbd></button>
          </div>
        </header>
        ${doc && html`
          <div class="editor">
            <div class="editor-head">
              <p>${file && file.note}</p>
              <code>${file && file.path}</code>
            </div>
            ${name === "SOUNDBOARD.toml" && html`
              <div class="editor-head switches" role="group" aria-label="Sons actifs">
                ${switches(doc.draft).map((item, i, all) => html`
                  <button key=${i} type="button" role="switch" class="filter" aria-checked=${item.on ? "true" : "false"}
                          disabled=${i > 0 && !all[0].on} onClick=${() => turn(item)}
                          title=${`${item.on ? "Couper" : "Activer"} ${item.name ?? "toute la soundboard"}`}>
                    ${item.name ?? "Soundboard"}</button>`)}
              </div>`}
            <textarea key=${name} spellcheck=${false} aria-label=${`Contenu de ${name}`} value=${doc.draft}
                      onKeyDown=${(e) => {
                        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
                          e.preventDefault();
                          if (dirty) save();
                        }
                      }}
                      onInput=${(e) => patch(name, { draft: e.target.value, note: note && note.conflict ? note : null })}></textarea>
            <div class=${`editor-foot ${note ? note.kind : ""}`} role="status">
              <span>${note ? note.text
                : dirty ? "Modifications non enregistrées."
                  : file && file.service ? (file.hot_reload
                    ? `${file.service} relit ce fichier tout seul, sans redémarrage.`
                    : `${file.service} lit ce fichier à son démarrage.`) : "À jour."}</span>
              ${note && note.conflict && html`
                <button type="button" class="btn small" onClick=${() => patch(name, { text: note.conflict.text, draft: note.conflict.text, mtime: note.conflict.mtime, note: null })}>Prendre la version du disque</button>
                <button type="button" class="btn small" onClick=${() => save(note.conflict.mtime)}>Écraser avec la mienne</button>`}
              ${note && note.service && html`
                <button type="button" class="btn small" onClick=${async () => { if (await act(note.service, "restart")) patch(name, { note: { kind: "ok", text: `Redémarrage de ${note.service} demandé.` } }); }}>
                  <${Icon} name="restart" />Redémarrer ${note.service}</button>`}
              <span class="count">${plural(doc.draft.split("\n").length, "ligne")}, ${plural(doc.draft.length, "caractère")}</span>
            </div>
          </div>`}
      </main>
    </div>`;
}
