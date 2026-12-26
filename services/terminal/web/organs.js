// What each service is in the body of Aletheia, and the silk that it wears.
//
// A silk is the pattern of a jockey: on a race track, a pattern and two colours
// are sufficient to know a runner from far away. Here they do the same work for
// the services. A service that is not in this table gets a silk from its name.
import { html } from "/web/vendor/htm-preact.module.js";
import { holders } from "/web/ui.js";

// role: what it is for her. at: the organ, in units of the model (1728 x 2304).
// out: the nerve carries what she gives, not what she receives.
const ORGANS = {
  nats: { role: "système nerveux", at: [856, 560], silk: ["chevrons", "c", "b"] },
  datastores: { role: "archives", at: [856, 700], silk: ["hoops", "e", "p"] },
  "llama-server": { role: "intelligence", at: [820, 150], silk: ["star", "b", "e"] },
  "llama-server-qwen": { role: "intelligence", at: [820, 150], silk: ["star", "c", "p"] },
  "llama-server-bonsai": { role: "intelligence", at: [820, 150], silk: ["star", "p", "c"] },
  "llama-server-aletheia": { role: "intelligence", at: [820, 150], silk: ["star", "e", "b"] },
  "llama-server-aletheia-qwen": { role: "intelligence", at: [820, 150], silk: ["star", "c", "b"] },
  "llama-server-aletheia-qwen-dpo": { role: "intelligence", at: [820, 150], silk: ["star", "b", "c"] },
  "llama-server-luth": { role: "intelligence", at: [820, 150], silk: ["star", "p", "e"] },
  "llama-server-lfm3-vl": { role: "regard", at: [800, 305], silk: ["diamond", "e", "b"] },
  "llama-server-embed": { role: "sens des mots", at: [930, 170], silk: ["checks", "p", "c"] },
  cortex: { role: "aiguillage", at: [856, 130], silk: ["quarters", "c", "p"] },
  hippocampe: { role: "mémoire", at: [980, 220], silk: ["sash", "b", "c"] },
  limbic: { role: "humeur", at: [800, 620], silk: ["spot", "p", "c"] },
  lobe_frontal: { role: "pensée", at: [856, 215], silk: ["ring", "b", "e"] },
  io_oreilles: { role: "ouïe", at: [1010, 90], silk: ["stripes", "c", "p"] },
  io_oreilles_discord: { role: "ouïe, sur Discord", at: [1010, 90], silk: ["stripes", "e", "b"] },
  io_voix: { role: "voix", at: [856, 398], silk: ["halves", "b", "c"], out: true },
  io_voix_muet: { role: "voix, sur le bus", at: [856, 398], silk: ["halves", "p", "e"], out: true },
  io_yeux: { role: "vue", at: [915, 305], silk: ["diamond", "c", "b"] },
  io_yeux_lfm: { role: "vue", at: [915, 305], silk: ["diamond", "p", "c"] },
  io_visage: { role: "visage", at: [770, 350], silk: ["spots", "c", "p"], out: true },
  io_discord: { role: "vie sociale", at: [1050, 640], silk: ["cross", "e", "p"], out: true },
  io_text: { role: "courrier", at: [660, 640], silk: ["cross", "b", "e"] },
  benchmark: { role: "chronomètre", at: [856, 760], silk: ["checks", "e", "p"] },
};

const PATTERNS = {
  hoops: html`<path d="M0 6h40v7H0zM0 20h40v7H0zM0 34h40v6H0z" />`,
  stripes: html`<path d="M5 0h6v40H5zM17 0h6v40h-6zM29 0h6v40h-6z" />`,
  sash: html`<path d="M-4 30 30-4h14v6L6 40H-4z" />`,
  chevrons: html`<path d="M0 10 20 24 40 10v9L20 33 0 19zM0-6 20 8 40-6v9L20 17 0 3zM0 26l20 14 20-14v9L20 49 0 35z" />`,
  quarters: html`<path d="M0 0h20v20H0zM20 20h20v20H20z" />`,
  halves: html`<path d="M20 0h20v40H20z" />`,
  spot: html`<circle cx="20" cy="20" r="9.5" />`,
  ring: html`<path fill-rule="evenodd" d="M20 7a13 13 0 1 0 0 26 13 13 0 0 0 0-26zm0 6.5a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13z" />`,
  diamond: html`<path d="M20 5 34 20 20 35 6 20z" />`,
  star: html`<path d="m20 5 4.2 10.2L35 16l-8.3 7.2L29.3 34 20 28.2 10.7 34l2.6-10.8L5 16l10.8-.8z" />`,
  cross: html`<path d="M-2 4 4-2l16 16L36-2l6 6-16 16 16 16-6 6-16-16L4 42l-6-6 16-16z" />`,
  checks: html`<path d="M0 0h10v10H0zM20 0h10v10H20zM10 10h10v10H10zM30 10h10v10H30zM0 20h10v10H0zM20 20h10v10H20zM10 30h10v10H10zM30 30h10v10H30z" />`,
  spots: html`<path d="M12 7a4.5 4.5 0 1 0 .01 0zM28 7a4.5 4.5 0 1 0 .01 0zM20 16a4.5 4.5 0 1 0 .01 0zM8 20a4.5 4.5 0 1 0 .01 0zM32 20a4.5 4.5 0 1 0 .01 0zM14 27a4.5 4.5 0 1 0 .01 0zM26 27a4.5 4.5 0 1 0 .01 0z" />`,
};
const COLOURS = { c: "var(--casaque)", p: "var(--papier)", b: "var(--ble)", e: "var(--encre)" };

const guess = (name) => {
  let n = 7;
  for (const char of name) n = (n * 31 + char.charCodeAt(0)) >>> 0;
  const kinds = Object.keys(PATTERNS);
  const pairs = ["cp", "cb", "eb", "ep", "be", "pc", "bc", "pe"];
  const pair = pairs[(n >>> 8) % pairs.length];
  return { role: "", at: [856, 640], silk: [kinds[n % kinds.length], pair[0], pair[1]] };
};
export const organ = (name) => ORGANS[name] || guess(name);
export const isOrgan = (name) => name in ORGANS;

/**
 * What a profile gives now. A service of the profile can have its device taken:
 * - by one with the same role, for example another model on the same port. It is
 *   a stand-in: it takes the place in the profile, and nothing stops it;
 * - by one with a different role. It is a rival: the profile cannot start whole
 *   before it stops, and the reader must accept that.
 */
export function cast(snap, profile) {
  const members = [];
  const standIns = [];
  const rivals = [];
  for (const name of snap.profiles[profile] || []) {
    const s = snap.services.find((one) => one.name === name);
    if (!s) continue;
    const [holder] = holders(snap.services, s);
    const twin = holder && organ(holder).role === organ(name).role;
    if (twin) standIns.push(holder);
    else if (holder) rivals.push(holder);
    members.push(twin ? snap.services.find((one) => one.name === holder) : s);
  }
  return { members, standIns, rivals };
}

/** The round silk of a service. Its rim gives the state. */
export function Silk({ name, status }) {
  const [pattern, ground, mark] = organ(name).silk;
  return html`
    <span class=${`silk ${status || ""}`} aria-hidden="true">
      <svg viewBox="0 0 40 40">
        <circle cx="20" cy="20" r="20" style=${{ fill: COLOURS[ground] }} />
        <g style=${{ fill: COLOURS[mark] }}>${PATTERNS[pattern]}</g>
      </svg>
    </span>`;
}
