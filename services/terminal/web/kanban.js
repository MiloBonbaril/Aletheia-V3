// The Kanban tab: the tickets of the repository, and the GitHub issues.
import { html, useState, useEffect, useRef } from "/web/vendor/htm-preact.module.js";
import {
  Icon, Segmented, ConfirmButton, Empty, useStored, markUnsaved, toast, plural, fold,
} from "/web/ui.js";
import { Silk, isOrgan } from "/web/organs.js";

// Les cinq colonnes, dans l'ordre du flux. La clé est le slug ASCII écrit dans
// le fichier ; le libellé est ce que la console montre.
const COLUMNS = [
  ["en-attente", "En attente"],
  ["en-cours", "En cours"],
  ["termine", "Terminé"],
  ["bloque", "Bloqué"],
  ["amelioration-continue", "Amélioration continue"],
];
const PRIORITIES = ["haute", "normale", "basse"];
// La colonne des terminés grossit sans fin. On montre les plus récents et on
// déplie le reste : aucun fichier n'est déplacé, aucun ticket n'est archivé.
const DONE_SHOWN = 10;
const recent = (a, b) => (b.updated || "").localeCompare(a.updated || "") || b.id - a.id;

const sendTicket = (id, method, body) => fetch(id == null ? "/api/tickets" : `/api/tickets/${id}`, {
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

// ---------- the panel of one ticket ----------

// The drafts that no file holds yet, by ticket: { draft, base }. They live
// outside the panel, thus a closed panel or another tab never loses a text.
const drafts = new Map();
const fieldsOf = (t) => ({
  title: t.title, service: t.service || "", priority: t.priority || "", status: t.status, body: t.body,
});
const same = (a, b) => Object.keys(a).every((k) => a[k] === b[k]);

function TicketPanel({ t, services, onClose, onSaved, onDeleted }) {
  // `mtime` est la version que l'on a sous les yeux. Avec un brouillon, il ne
  // suit pas les mises à jour du flux, sinon le garde-fou ne garde rien.
  const [state, setState] = useState(() => drafts.get(t.id)
    || { draft: fieldsOf(t), base: fieldsOf(t), mtime: t.mtime });
  const [note, setNote] = useState(null);
  const [saving, setSaving] = useState(false);
  const { draft, base, mtime } = state;
  const dirty = !same(draft, base);

  const keep = (next) => {
    const changed = !same(next.draft, next.base);
    if (changed) drafts.set(t.id, next); else drafts.delete(t.id);
    markUnsaved(`ticket:${t.id}`, changed);
    setState(next);
  };
  const take = (ticket) => { keep({ draft: fieldsOf(ticket), base: fieldsOf(ticket), mtime: ticket.mtime }); setNote(null); };
  const set = (key) => (e) => { keep({ ...state, draft: { ...draft, [key]: e.target.value } }); };

  // Sans brouillon, il n'y a rien à protéger: le panneau suit le disque.
  useEffect(() => { if (!dirty && t.mtime !== mtime) take(t); }, [t.mtime]);

  const save = async (over) => {
    if (saving) return;
    setSaving(true);
    try {
      const { body, ...changes } = draft;
      const response = await sendTicket(t.id, "PUT", { changes, body, mtime: over ?? mtime });
      const payload = await response.json().catch(() => ({}));
      if (response.status === 409 && payload.ticket) {
        onSaved(payload.ticket);
        setNote({ kind: "warn", text: "Le ticket a changé sur le disque depuis l'ouverture.", disk: payload.ticket });
      } else if (!response.ok) {
        setNote({ kind: "err", text: "Le daemon a refusé l'écriture." });
      } else {
        take(payload.ticket);
        onSaved(payload.ticket);
        setNote({ kind: "ok", text: "Enregistré." });
      }
    } catch {
      setNote({ kind: "err", text: "Le daemon ne répond pas. Rien n'est enregistré." });
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    const response = await sendTicket(t.id, "DELETE", { mtime }).catch(() => null);
    if (!response || !response.ok) {
      setNote({ kind: "err", text: "Suppression refusée : le ticket a changé sur le disque." });
      return;
    }
    drafts.delete(t.id);
    markUnsaved(`ticket:${t.id}`, false);
    onDeleted(t.id);
  };

  return html`
    <aside class="panel ticket" aria-label=${`Ticket ${t.id}`}
           onKeyDown=${(e) => {
             if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); if (dirty) save(); }
             if (e.key === "Escape") onClose();
           }}>
      <header class="panel-head">
        <div class="panel-title">
          <h2>Ticket ${t.id}</h2>
          <button type="button" class="icon-btn" onClick=${onClose} title="Fermer (Échap)" aria-label="Fermer le ticket"><${Icon} name="x" /></button>
        </div>
        <p class="facts">${t.file}, créé le ${t.created}, modifié le ${t.updated}</p>
      </header>
      <div class="form">
        <label>Titre<input value=${draft.title} onInput=${set("title")}
          ref=${(el) => { if (el && !el.dataset.seen) { el.dataset.seen = "1"; el.focus(); if (draft.title === "Nouveau ticket") el.select(); } }} /></label>
        <div class="form-row">
          <label>Statut
            <select value=${draft.status} onChange=${set("status")}>
              ${COLUMNS.map(([key, label]) => html`<option key=${key} value=${key}>${label}</option>`)}
            </select></label>
          <label>Priorité
            <select value=${draft.priority} onChange=${set("priority")}>
              <option value="">Aucune</option>
              ${PRIORITIES.map((p) => html`<option key=${p} value=${p}>${p[0].toUpperCase() + p.slice(1)}</option>`)}
            </select></label>
          <label>Service<input list="ticket-services" value=${draft.service} placeholder="Aucun" onInput=${set("service")} /></label>
          <datalist id="ticket-services">${services.map((s) => html`<option key=${s} value=${s}></option>`)}</datalist>
        </div>
        <label class="grow">Description<textarea spellcheck=${false} value=${draft.body} onInput=${set("body")}></textarea></label>
      </div>
      <footer class="panel-foot">
        <p class=${note ? note.kind : ""} role="status">${note ? note.text : dirty ? "Modifications non enregistrées." : "À jour."}</p>
        ${note && note.disk && html`
          <button type="button" class="btn small" onClick=${() => take(note.disk)}>Prendre la version du disque</button>
          <button type="button" class="btn small" onClick=${() => save(note.disk.mtime)}>Écraser avec la mienne</button>`}
        <div class="panel-foot-actions">
          <${ConfirmButton} class="quiet danger" confirm="Confirmer la suppression" onConfirm=${remove}><${Icon} name="trash" />Supprimer<//>
          <button type="button" class="btn primary" disabled=${!dirty || saving || !draft.title.trim()} onClick=${() => save()}>Enregistrer <kbd>Ctrl S</kbd></button>
        </div>
      </footer>
    </aside>`;
}

// ---------- cards and columns ----------

function TicketCard({ t, open, onDragStart, onOpen }) {
  return html`
    <article class=${`tk ${open ? "selected" : ""}`} draggable=${true}
             onDragStart=${(e) => onDragStart(e, t)} onClick=${onOpen}>
      <button type="button" class="tk-title" onClick=${(e) => { e.stopPropagation(); onOpen(); }}>${t.title}</button>
      <div class="tk-meta">
        <span>${t.id}</span>
        ${t.service && html`<span class="tk-service">${isOrgan(t.service) && html`<${Silk} name=${t.service} />`}${t.service}</span>`}
        ${t.priority && t.priority !== "normale" && html`<span class=${`chip ${t.priority === "haute" ? "err" : ""}`}>${t.priority}</span>`}
        ${drafts.has(t.id) && html`<span class="chip warn">brouillon</span>`}
      </div>
    </article>`;
}

// Une carte d'issue est un lien, pas un article cliquable: le seul endroit où
// l'on peut agir sur une issue est github.com. `draggable=false` parce qu'un
// navigateur laisse glisser un lien par défaut, et que ce board n'écrit rien.
function IssueCard({ i }) {
  return html`
    <a class=${`tk issue ${i.closed ? "closed" : ""}`} href=${i.url} draggable=${false}
       target="_blank" rel="noreferrer" title="Ouvrir sur github.com">
      <span class="tk-title">${i.title}</span>
      <div class="tk-meta">
        <span>#${i.number}</span>
        ${i.labels.map((l) => html`<span key=${l} class="chip">${l}</span>`)}
        <time>${i.updated}</time>
      </div>
    </a>`;
}

/** One column. `limited` limits it to the first cards, with a button for the rest. */
function Column({ id, label, items, card, limited, drop }) {
  const [all, setAll] = useState(false);
  const [over, setOver] = useState(false);
  const hidden = limited && !all ? Math.max(0, items.length - DONE_SHOWN) : 0;
  const target = drop ? {
    onDragOver: (e) => { e.preventDefault(); if (!over) setOver(true); },
    // A move onto a card inside the column also gives a dragleave: ignore it.
    onDragLeave: (e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOver(false); },
    onDrop: (e) => { e.preventDefault(); setOver(false); drop(); },
  } : {};
  return html`
    <section class=${`col ${id} ${over ? "over" : ""}`} aria-label=${label} ...${target}>
      <header><h2>${label}</h2><span>${items.length}</span></header>
      <div class="stack">
        ${(hidden ? items.slice(0, DONE_SHOWN) : items).map(card)}
        ${items.length === 0 && html`<p class="col-empty">${drop ? "Dépose un ticket ici" : "Rien ici"}</p>`}
        ${hidden > 0 && html`<button type="button" class="btn small quiet" onClick=${() => setAll(true)}>Voir ${hidden} de plus</button>`}
        ${limited && all && items.length > DONE_SHOWN && html`<button type="button" class="btn small quiet" onClick=${() => setAll(false)}>Replier</button>`}
      </div>
    </section>`;
}

// ---------- the tab ----------

export function KanbanTab({ tickets, setTickets }) {
  const [which, setWhich] = useStored("terminal.board", "tickets", (v) => v === "tickets" || v === "issues");
  const [issues, setIssues] = useState(null);
  const [issuesError, setIssuesError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [service, setService] = useState("*");
  const [query, setQuery] = useState("");
  const [openId, setOpenId] = useState(null);
  const dragged = useRef(null);
  const onTickets = which === "tickets";
  const open = onTickets && tickets.find((t) => t.id === openId);
  const services = [...new Set(tickets.map((t) => t.service).filter(Boolean))].sort();
  const wanted = fold(query.trim());
  const match = (...parts) => !wanted || fold(parts.join(" ")).includes(wanted);
  const visible = tickets.filter((t) => (service === "*" || t.service === service)
    && match(t.id, t.title, t.service || "", t.body || ""));

  const replace = (ticket) => setTickets((prev) => prev.map((t) => (t.id === ticket.id ? ticket : t)));

  // Le daemon garde le board quelques minutes: l'afficher ne relance `gh` que
  // lorsque le cache a expiré, et `force` est ce que le bouton envoie.
  const loadIssues = async (force) => {
    setLoading(true);
    try {
      const response = await fetch(force ? "/api/issues?force=1" : "/api/issues");
      const state = await response.json();
      setIssues(state);
      setIssuesError(state.error || null);
    } catch {
      // Un échec n'efface rien: les issues déjà lues restent à l'écran. Sans
      // board de repli, le corps resterait en chargement pour toujours.
      setIssues((prev) => prev || { columns: [], total: 0, checked: null });
      setIssuesError("Le daemon ne répond pas.");
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => { if (!onTickets) loadIssues(false); }, [which]);

  // Le board donne l'identifiant, la date et le nom du fichier. Le ticket naît
  // avec un titre d'attente, et le panneau s'ouvre pour l'écrire.
  const create = async () => {
    const response = await sendTicket(null, "POST", { changes: { title: "Nouveau ticket" } }).catch(() => null);
    const payload = response ? await response.json().catch(() => ({})) : {};
    if (!response || !response.ok) { toast("Le daemon a refusé la création du ticket", "err"); return; }
    // The stream can give the new ticket before this answer: do not add it twice.
    setTickets((prev) => [...prev.filter((t) => t.id !== payload.ticket.id), payload.ticket]);
    setService("*");
    setQuery("");
    setOpenId(payload.ticket.id);
  };

  const onDragStart = (e, t) => {
    dragged.current = t;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(t.id));  // Firefox refuse un glissement sans données
  };

  // `mtime` est la version que le navigateur a lue. Le daemon refuse d'écrire
  // par-dessus une version qu'il n'a jamais montrée: un agent écrit le même
  // fichier depuis une autre session.
  const drop = (status) => async () => {
    // La carte saisie ne sert qu'une fois. Sans cela, un fichier lâché depuis le
    // bureau déplacerait la carte du glissement précédent.
    const t = dragged.current;
    dragged.current = null;
    if (!t || t.status === status) return;
    replace({ ...t, status });  // la carte bouge tout de suite, le daemon confirme
    const response = await sendTicket(t.id, "PUT", { changes: { status }, mtime: t.mtime }).catch(() => null);
    const body = response ? await response.json().catch(() => ({})) : {};
    if (response && response.ok) { replace(body.ticket); return; }
    replace(body.ticket || t);
    toast(!response ? "Le daemon ne répond pas : la carte reprend sa place"
      : response.status === 409 ? `Le ticket ${t.id} a changé sur le disque : la carte reprend cette version`
        : `Le daemon a refusé de déplacer le ticket ${t.id}`, "err");
  };

  return html`
    <div class="body">
      <main class="main kanban">
        <header class="page-head">
          <div class="page-title"><h1>Kanban</h1></div>
          <${Segmented} label="Tableau" value=${which} onChange=${setWhich} options=${[["tickets", "Tickets"], ["issues", "Issues GitHub"]]} />
          ${!onTickets && html`<p class="page-facts"><span>Lecture seule${issues && issues.checked ? `, lu à ${issues.checked}` : ""}</span></p>`}
          <div class="page-actions">
            <label class="search">
              <${Icon} name="search" />
              <input type="search" placeholder="Chercher" aria-label="Chercher dans le tableau" value=${query} onInput=${(e) => setQuery(e.target.value)} />
            </label>
            ${onTickets ? html`
              <select aria-label="Service" value=${service} onChange=${(e) => setService(e.target.value)}>
                <option value="*">Tous les services</option>
                ${services.map((s) => html`<option key=${s} value=${s}>${s}</option>`)}
              </select>
              <button type="button" class="btn primary" onClick=${create}><${Icon} name="plus" />Nouveau ticket</button>`
            : html`
              <button type="button" class="btn" onClick=${() => loadIssues(true)} disabled=${loading}>
                <${Icon} name="restart" />${loading ? "Lecture de GitHub" : "Rafraîchir"}</button>`}
          </div>
        </header>
        ${!onTickets && issuesError && html`<p class="notice err" role="alert">${issuesError}</p>`}
        ${onTickets
          ? tickets.length === 0
            ? html`<${Empty} title="Aucun ticket"><p>La feuille de route vit dans le dossier <code>tickets/</code>.</p>
                <button type="button" class="btn primary" onClick=${create}><${Icon} name="plus" />Nouveau ticket</button><//>`
            : html`
              <div class="cols" key="tickets">
                ${COLUMNS.map(([status, label]) => {
                  const found = visible.filter((t) => t.status === status);
                  const done = status === "termine";
                  return html`<${Column} key=${status} id=${status} label=${label} limited=${done} drop=${drop(status)}
                    items=${done ? found.sort(recent) : found}
                    card=${(t) => html`<${TicketCard} key=${t.id} t=${t} open=${openId === t.id}
                      onDragStart=${onDragStart} onOpen=${() => setOpenId(t.id)} />`} />`;
                })}
              </div>`
          : !issues
            ? html`<${Empty} title="Lecture des issues sur GitHub" />`
            // Les colonnes arrivent du daemon avec leur clé, leur libellé et leurs
            // cartes: le classement par label de triage vit côté Python.
            : html`
              <div class="cols" key="issues">
                ${issues.columns.map((c) => html`<${Column} key=${c.key} id=${c.key} label=${c.label} limited=${c.key === "fermees"}
                  items=${c.issues.filter((i) => match(i.number, i.title, ...i.labels))}
                  card=${(i, n) => html`<${IssueCard} key=${i.number || `?${n}`} i=${i} />`} />`)}
              </div>`}
      </main>
      ${open && html`
        <${TicketPanel} key=${open.id} t=${open} services=${services} onClose=${() => setOpenId(null)} onSaved=${replace}
                        onDeleted=${(id) => { setTickets((prev) => prev.filter((t) => t.id !== id)); setOpenId(null); }} />`}
    </div>`;
}
