// The Avatar tab: her dressing room. Her emotions, her gestures and her mouth
// operate here with no service, on the portrait of the console. The page of the
// engine (io_visage, ../2D_Aletheia) stays one click away in its frame: it is
// the renderer that OBS shows (docs/adr/0009).
import { html, useState, useEffect } from "/web/vendor/htm-preact.module.js";
import { Icon, Status, Segmented, act, copyText, isBusy, plural } from "/web/ui.js";
import { Loge } from "/web/loge.js";
import { vocabulary, holdEmotion, gesture, say, hush, useSpeaking } from "/web/her.js";

// Les états du pont NATS que /api/health du serveur de l'avatar donne.
const NATS_FR = { connected: "connecté", connecting: "connexion", reconnecting: "reconnexion", off: "coupé" };
const EMOTIONS = {
  neutral: "Neutre", content: "Contente", joy: "Joyeuse", excited: "Émerveillée", love: "Attendrie", proud: "Fière",
  teasing: "Taquine", thinking: "Pensive", surprise: "Surprise", embarrassed: "Gênée", sleepy: "Fatiguée",
  sadness: "Triste", dismay: "Dépitée", fear: "Effrayée", anger: "En colère", disgust: "Dégoûtée",
};
const GESTURES = {
  nod: "Acquiescer", nodTwice: "Oui, oui", shake: "Faire non", tilt: "Pencher la tête", bounce: "Sautiller", laugh: "Rire",
  startle: "Sursauter", attention: "Dresser l'oreille", earFlick: "Oreille gauche", earFlickR: "Oreille droite",
  earsDown: "Baisser les oreilles", tailWag: "Remuer la queue", wink: "Clin d'œil", lookAround: "Regarder autour",
  shrug: "Hausser les épaules", sigh: "Soupirer", wave: "Saluer",
};

export function AvatarTab({ s, avatar }) {
  const [words, setWords] = useState(null);
  const [emotion, setEmotion] = useState(null);
  const [view, setView] = useState("bust");
  const [line, setLine] = useState("Bonjour tout le monde, c'est moi !");
  const [frame, setFrame] = useState(false);
  const speaking = useSpeaking();

  useEffect(() => {
    vocabulary().then(setWords);
    return () => { holdEmotion(null); hush(); };
  }, []);
  const hold = (name) => {
    const next = name === emotion ? null : name;
    setEmotion(next);
    holdEmotion(next);
  };

  const up = Boolean(s) && s.status === "running";
  const ui = (s && s.ui) || "";
  const obs = ui && `${ui.replace(/\/$/, "")}/obs?view=bust`;
  const live = frame && up && avatar.up;
  const order = (known, labels) => Object.keys(labels).filter((k) => known.includes(k));

  return html`
    <div class="body">
      <main class="main avatar">
        ${live
          ? html`<div class="stage"><iframe key=${s.pid} src=${ui} title="Moteur d'animation d'Aletheia" allow="autoplay; clipboard-write"></iframe></div>`
          : html`
            <${Loge} view=${view}>
              <${Segmented} label="Cadrage" value=${view} onChange=${setView} options=${[["face", "Visage"], ["bust", "Buste"], ["full", "En pied"]]} />
            <//>`}
        <section class="dressing">
          <h1>Avatar</h1>
          ${!live && html`
            ${words === null
              ? html`<p class="lead">Son moteur d'animation n'est pas là. Lance <code>portrait.py</code> dans services/terminal pour l'installer.</p>`
              : html`
                <form class="say" onSubmit=${(e) => { e.preventDefault(); if (speaking) hush(); else say(line); }}>
                  <input value=${line} aria-label="Phrase à articuler" onInput=${(e) => setLine(e.target.value)} />
                  <button type="submit" class="btn primary" disabled=${!line.trim()}>${speaking ? "Couper" : "Articuler"}</button>
                </form>
                <h2>Émotions</h2>
                <div class="choices" role="group" aria-label="Émotions">
                  ${order(words.emotions, EMOTIONS).map((k) => html`
                    <button key=${k} type="button" class="choice" aria-pressed=${emotion === k ? "true" : "false"} onClick=${() => hold(k)}>${EMOTIONS[k]}</button>`)}
                </div>
                <h2>Gestes</h2>
                <div class="choices" role="group" aria-label="Gestes">
                  ${order(words.gestures, GESTURES).map((k) => html`
                    <button key=${k} type="button" class="choice" onClick=${() => gesture(k)}>${GESTURES[k]}</button>`)}
                </div>`}`}
          ${!s ? html`<p class="lead">${avatar.service} n'est pas dans services.toml.</p>` : html`
            <div class="onair">
              <div class="onair-head"><h2>À l'antenne</h2><${Status} status=${s.status} /></div>
              <p>${up
                ? `${plural(avatar.renderers, "rendu")} en ligne, pont NATS ${NATS_FR[avatar.nats] || "injoignable"}. Ici tu répètes : le stream montre la page d'${s.name}.`
                : s.status === "crashed" ? `${s.name} est tombé avec le code ${s.exit_code}. Ses dernières lignes sont dans l'onglet Services.`
                  : `Ici tu répètes. Le stream montre la page d'${s.name}, qui est arrêté.`}</p>
              <div class="onair-actions">
                ${up ? html`
                  <button type="button" class="btn" disabled=${!avatar.up} onClick=${() => setFrame(!frame)}>${live ? "Revenir à la loge" : "Voir la page du stream"}</button>
                  <button type="button" class="btn" onClick=${() => act(s.name, "restart")}><${Icon} name="restart" />Redémarrer</button>
                  <button type="button" class="btn" onClick=${() => act(s.name, "stop")}><${Icon} name="stop" />Arrêter</button>`
                : html`<button type="button" class="btn primary" disabled=${isBusy(s)} onClick=${() => act(s.name, "start")}><${Icon} name="play" />Démarrer ${s.name}</button>`}
                ${obs && html`<button type="button" class="btn" title=${obs} onClick=${() => copyText(obs, "URL OBS")}><${Icon} name="copy" />Copier l'URL OBS</button>`}
                ${ui && up && html`<a class="btn" href=${ui} target="_blank" rel="noopener"><${Icon} name="external" />Ouvrir à part</a>`}
              </div>
            </div>`}
        </section>
      </main>
    </div>`;
}
