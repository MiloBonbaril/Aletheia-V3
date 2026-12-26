// The Chat tab: it does the work of io_text from the browser. The composer is
// also under Aletheia in the scene, with the same draft.
import { html, useState, useEffect, useRef } from "/web/vendor/htm-preact.module.js";
import { Icon, clock } from "/web/ui.js";
import { Loge } from "/web/loge.js";
import { lookAt } from "/web/her.js";

// The draft lives outside the component: a change of tab does not lose it.
let kept = "";

export function Composer({ connected, onTyping, onSent, focus }) {
  const [draft, setDraft] = useState(kept);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const input = useRef(null);

  const write = (text) => {
    kept = text;
    setDraft(text);
    if (onTyping) onTyping(Boolean(text.trim()));
  };
  useEffect(() => {
    if (onTyping) onTyping(Boolean(kept.trim()));
    return () => { if (onTyping) onTyping(false); };
  }, []);
  useEffect(() => { if (focus && connected && input.current) input.current.focus({ preventScroll: true }); }, [connected]);
  // The field grows with the text, up to the max-height of the style sheet.
  useEffect(() => {
    const field = input.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${field.scrollHeight}px`;
  }, [draft]);

  const send = async () => {
    const text = draft.trim();
    if (!text || sending || !connected) return;
    setSending(true);
    setError(null);
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text }),
      });
      if (!response.ok) { setError(await response.text()); return; }
      write("");
      if (onSent) onSent();
    } catch {
      setError("Le daemon ne répond pas. Ton message est toujours dans le champ.");
    } finally {
      setSending(false);
      if (input.current) input.current.focus({ preventScroll: true });
    }
  };
  // She looks at what the user writes, not at the pointer.
  const show = () => {
    const box = input.current.getBoundingClientRect();
    lookAt(box.left + box.width * Math.min(0.9, 0.1 + input.current.value.length / 60), box.top, 0.3);
  };

  return html`
    <form class="composer" onSubmit=${(e) => { e.preventDefault(); send(); }}>
      ${error && html`<p class="send-error" role="alert">${error}</p>`}
      <textarea ref=${input} rows="1" value=${draft} disabled=${!connected} aria-label="Message pour Aletheia"
                placeholder=${connected ? "Écris à Aletheia" : "Le bus NATS est hors ligne"}
                onKeyDown=${(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
                }}
                onInput=${(e) => { write(e.target.value); show(); }}></textarea>
      <button type="submit" class="send" disabled=${!connected || sending || !draft.trim()}
              title="Envoyer (Entrée)" aria-label="Envoyer"><${Icon} name="up" /></button>
    </form>`;
}

export function ChatTab({ messages, connected, state, onTyping }) {
  const box = useRef(null);
  const stuck = useRef(true);
  // On colle au bas, sauf si le lecteur est remonté lire un message précédent.
  useEffect(() => {
    if (stuck.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [messages]);
  const last = messages.reduce((id, m) => (m.role === "aletheia" && m.text ? m.id : id), null);

  return html`
    <div class="body">
      <main class="main chat">
        <${Loge} view="talk" />
        <section class="talk">
          <h1>Aletheia ${state.verb}</h1>
          <div class="thread" ref=${box} role="log" aria-label="Conversation" tabindex="0"
               onScroll=${(e) => {
                 const t = e.currentTarget;
                 stuck.current = t.scrollHeight - t.scrollTop - t.clientHeight < 40;
               }}>
            ${messages.length === 0
              ? html`
                <div class="talk-empty">
                  <p class="line">${connected ? "Dis-lui bonjour." : "Elle n'entend rien pour l'instant."}</p>
                  <p>${connected
                    ? "Les 200 derniers messages restent ici jusqu'à l'arrêt du daemon."
                    : "Le bus NATS est hors ligne. Réveille-la pour lui parler."}</p>
                  ${!connected && html`<a class="cta" href="#services">Aller la réveiller</a>`}
                </div>`
              : messages.map((m) => html`
                  <div class=${`msg ${m.role} ${m.id === last ? "last" : ""}`} key=${m.id}>
                    <p class="line">
                      <span class="sr-only">${m.role === "moi" ? "Moi : " : "Aletheia : "}</span>
                      ${m.text || (m.done ? html`<i>Elle a choisi de se taire.</i>` : "")}
                      ${!m.done && html`<span class="caret"></span>`}
                    </p>
                    <span class="at">${m.channel === "voice" && "à voix haute, "}${clock(m.t)}</span>
                  </div>`)}
          </div>
          <${Composer} connected=${connected} onTyping=${onTyping} focus onSent=${() => { stuck.current = true; }} />
          <p class="composer-hint"><kbd>Entrée</kbd> envoie, <kbd>Maj</kbd> <kbd>Entrée</kbd> va à la ligne</p>
        </section>
      </main>
    </div>`;
}
