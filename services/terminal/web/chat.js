// The Chat tab: it does the work of io_text from the browser.
import { html, useState, useEffect, useRef } from "/web/vendor/htm-preact.module.js";
import { Icon, Empty, clock } from "/web/ui.js";

// The draft lives outside the component: a change of tab does not lose it.
let kept = "";

export function ChatTab({ messages, connected }) {
  const [draft, setDraft] = useState(kept);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const box = useRef(null);
  const input = useRef(null);
  const stuck = useRef(true);

  const write = (text) => { kept = text; setDraft(text); };

  // On colle au bas, sauf si le lecteur est remonté lire un message précédent.
  useEffect(() => {
    if (stuck.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [messages]);
  useEffect(() => { if (connected && input.current) input.current.focus(); }, [connected]);
  // The field grows with the text, up to the max-height of the style sheet.
  useEffect(() => {
    const field = input.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${field.scrollHeight + 2}px`;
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
      stuck.current = true;
    } catch {
      setError("Le daemon ne répond pas. Ton message est toujours dans le champ.");
    } finally {
      setSending(false);
      if (input.current) input.current.focus();
    }
  };

  return html`
    <div class="body">
      <main class="main chat">
        <h1 class="sr-only">Chat</h1>
        <div class="thread" ref=${box} role="log" aria-label="Conversation" tabindex="0"
             onScroll=${(e) => {
               const t = e.currentTarget;
               stuck.current = t.scrollHeight - t.scrollTop - t.clientHeight < 40;
             }}>
          ${messages.length === 0
            ? html`
              <${Empty} title=${connected ? "Dis-lui bonjour" : "Aletheia n'entend rien pour l'instant"}>
                <p>${connected
                  ? "Les 200 derniers messages restent ici jusqu'à l'arrêt du daemon."
                  : "Le bus NATS est hors ligne. Démarre un profil pour lui parler."}</p>
                ${!connected && html`<a class="btn primary" href="#services">Voir les profils</a>`}
              <//>`
            : messages.map((m) => html`
                <div class=${`msg ${m.role}`} key=${m.id}>
                  ${m.role !== "moi" && html`<span class="msg-mark" aria-hidden="true"></span>`}
                  <div class="msg-body">
                    <div class="bubble">
                      <span class="sr-only">${m.role === "moi" ? "Moi : " : "Aletheia : "}</span>
                      ${m.text || (m.done ? html`<i>Elle a choisi de se taire.</i>` : "")}
                      ${!m.done && html`<span class="caret"></span>`}
                    </div>
                    <span class="at">${m.channel === "voice" && "à voix haute, "}${clock(m.t)}</span>
                  </div>
                </div>`)}
        </div>
        ${error && html`<p class="send-error" role="alert">${error}</p>`}
        <form class="composer" onSubmit=${(e) => { e.preventDefault(); send(); }}>
          <textarea ref=${input} rows="1" value=${draft} disabled=${!connected} aria-label="Message pour Aletheia"
                    placeholder=${connected ? "Écris à Aletheia" : "Le bus NATS est hors ligne"}
                    onKeyDown=${(e) => {
                      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
                    }}
                    onInput=${(e) => write(e.target.value)}></textarea>
          <button type="submit" class="btn primary round" disabled=${!connected || sending || !draft.trim()}
                  title="Envoyer (Entrée)" aria-label="Envoyer"><${Icon} name="up" /></button>
        </form>
        <p class="composer-hint"><kbd>Entrée</kbd> envoie, <kbd>Maj</kbd> <kbd>Entrée</kbd> va à la ligne</p>
      </main>
    </div>`;
}
