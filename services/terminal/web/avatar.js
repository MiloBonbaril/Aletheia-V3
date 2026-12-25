// The Avatar tab: the page of the animation engine (io_visage, ../2D_Aletheia)
// in a frame. The engine stays on its own server (docs/adr/0009). The frame is
// one more renderer: it obeys the commands as the OBS source does.
import { html } from "/web/vendor/htm-preact.module.js";
import { Icon, Status, Empty, act, copyText, isBusy, plural } from "/web/ui.js";

// Les états du pont NATS que /api/health du serveur de l'avatar donne.
const NATS_FR = { connected: "connecté", connecting: "connexion", reconnecting: "reconnexion", off: "coupé" };
const NATS_DOT = { connected: "running", connecting: "starting", reconnecting: "starting", off: "stopped" };

export function AvatarTab({ s, avatar }) {
  if (!s) {
    return html`<div class="body"><main class="main"><${Empty} title=${`${avatar.service} n'est pas dans services.toml`} /></main></div>`;
  }
  const up = s.status === "running";
  const ui = s.ui || "";
  const obs = ui && `${ui.replace(/\/$/, "")}/obs?view=bust`;

  // Le moteur répond: on montre le cadre. Le service tourne mais le serveur ne
  // répond pas encore: on attend, sans charger une page vide.
  let stage;
  if (up && avatar.up) {
    stage = html`<iframe key=${s.pid} src=${ui} title="Moteur d'animation d'Aletheia" allow="autoplay; clipboard-write"></iframe>`;
  } else if (up || s.status === "starting") {
    stage = html`<${Empty} title="Le serveur de l'avatar démarre" />`;
  } else {
    stage = html`
      <${Empty} title=${s.status === "crashed" ? `${s.name} est tombé (code ${s.exit_code})` : "L'avatar est arrêté"}>
        ${s.status === "crashed" && html`<p>Ses dernières lignes sont dans l'onglet Services.</p>`}
        <button type="button" class="btn primary" disabled=${isBusy(s)} onClick=${() => act(s.name, "start")}>
          <${Icon} name="play" />Démarrer ${s.name}</button>
      <//>`;
  }

  return html`
    <div class="body">
      <main class="main avatar">
        <header class="page-head">
          <div class="page-title"><h1>Avatar</h1><${Status} status=${s.status} /></div>
          ${up && html`
            <p class="page-facts">
              <span title="Pont NATS du serveur de l'avatar"><i class=${`dot ${NATS_DOT[avatar.nats] || "crashed"}`}></i>NATS ${NATS_FR[avatar.nats] || "injoignable"}</span>
              <span title="Pages qui dessinent l'avatar : ce cadre, la source OBS, l'aperçu">${plural(avatar.renderers, "rendu")}</span>
            </p>`}
          <div class="page-actions">
            ${obs && html`<button type="button" class="btn" title=${obs} onClick=${() => copyText(obs, "URL OBS")}><${Icon} name="copy" />URL OBS</button>`}
            ${ui && up && html`<a class="btn" href=${ui} target="_blank" rel="noopener"><${Icon} name="external" />Ouvrir à part</a>`}
            ${up && html`
              <button type="button" class="btn" onClick=${() => act(s.name, "restart")}><${Icon} name="restart" />Redémarrer</button>
              <button type="button" class="btn" onClick=${() => act(s.name, "stop")}><${Icon} name="stop" />Arrêter</button>`}
          </div>
        </header>
        <div class="stage">${stage}</div>
      </main>
    </div>`;
}
